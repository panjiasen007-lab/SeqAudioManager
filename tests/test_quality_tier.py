"""音质档位（``core/quality.py``）与列表/筛选接线的回归。

覆盖三层：
1. ``classify`` 的 11 档判据，重点是 DSD 的两种 ``dsd_rate`` 写法与
   「只体现在参数上」的 1bit/352.8k+；
2. ``TIER_RANK`` / ``TIER_ORDER`` 的排序自洽（穷尽 11 档、rank 严格递减）；
3. 列表层：``COLUMNS`` 第 15 项（index 14）是「音质」、取值对空 info 不抛异常、
   ``TrackFilterProxy.set_tier_filter`` 的「该档及以上」语义真的生效。

运行：``python -m pytest tests/test_quality_tier.py -q``（离屏，不需要显示器）。
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtWidgets import QApplication  # noqa: E402

from seqaudio.core.model import AudioInfo, Track  # noqa: E402
from seqaudio.core.quality import (  # noqa: E402
    TIER_COLORS,
    TIER_ORDER,
    TIER_RANK,
    QualityTier,
    classify,
)


def app() -> QApplication:
    """复用或新建 QApplication（Qt 一个进程只允许一个）。"""
    instance = QApplication.instance()
    return instance if instance is not None else QApplication([])


def info(**kwargs) -> AudioInfo:
    """按关键字造一个 AudioInfo（未给的字段用 dataclass 默认值）。"""
    return AudioInfo(**kwargs)


class DsdTierTest(unittest.TestCase):
    """DSD 四档：两种 ``dsd_rate`` 写法都要认。"""

    def test_dsd512_both_spellings(self) -> None:
        """DSD512 的查表写法与 ``xDSD`` 兜底写法必须同档。"""
        self.assertIs(classify(info(dsd_rate="DSD512")), QualityTier.DSD512)
        self.assertIs(classify(info(dsd_rate="512xDSD")), QualityTier.DSD512)

    def test_dsd256_both_spellings(self) -> None:
        """DSD256 两种写法。"""
        self.assertIs(classify(info(dsd_rate="DSD256")), QualityTier.DSD256)
        self.assertIs(classify(info(dsd_rate="256xDSD")), QualityTier.DSD256)

    def test_dsd128_both_spellings(self) -> None:
        """DSD128 两种写法。"""
        self.assertIs(classify(info(dsd_rate="DSD128")), QualityTier.DSD128)
        self.assertIs(classify(info(dsd_rate="128xDSD")), QualityTier.DSD128)

    def test_dsd64_both_spellings(self) -> None:
        """DSD64 两种写法。"""
        self.assertIs(classify(info(dsd_rate="DSD64")), QualityTier.DSD64)
        self.assertIs(classify(info(dsd_rate="64xDSD")), QualityTier.DSD64)

    def test_dsd_below_64_folds_into_dsd64(self) -> None:
        """低于 64 的 DSD（如 32xDSD）按最低档 DSD64 处理，不越界。"""
        self.assertIs(classify(info(dsd_rate="32xDSD")), QualityTier.DSD64)

    def test_dsd_rate_without_digits_falls_back_to_64(self) -> None:
        """``dsd_rate`` 非空但抽不出数字时按 DSD64 兜底，不抛异常。"""
        self.assertIs(classify(info(dsd_rate="DSD")), QualityTier.DSD64)

    def test_dsd_by_params_only(self) -> None:
        """只体现在参数上的 DSD：1bit + 2.8224MHz，``dsd_rate`` 为空。"""
        result = classify(info(bit_depth=1, sample_rate=2_822_400))
        self.assertIs(result, QualityTier.DSD64)

    def test_dsd_by_params_not_confused_with_lossy(self) -> None:
        """DSD 分支必须先于 PCM —— 否则 1bit 会掉进「有损」。"""
        result = classify(info(bit_depth=1, sample_rate=2_822_400, lossless=True))
        self.assertNotIn(result, (QualityTier.LOSSY, QualityTier.HIRES_LOSSY))

    def test_dsd_container_without_params(self) -> None:
        """格式是 DSF/DFF 但参数缺失：仍按 DSD 最低档，不判成有损。"""
        self.assertIs(classify(info(fmt="DSF")), QualityTier.DSD64)
        self.assertIs(classify(info(fmt="dff")), QualityTier.DSD64)


class PcmTierTest(unittest.TestCase):
    """PCM 各档判据。"""

    def test_24_192_is_master(self) -> None:
        """24bit/192kHz → 母带级（第一条母带判据）。"""
        self.assertIs(
            classify(info(bit_depth=24, sample_rate=192_000, lossless=True)),
            QualityTier.MASTER,
        )

    def test_32_96_is_master(self) -> None:
        """32bit/96kHz → 母带级（高位的深可以降采样率门槛）。"""
        self.assertIs(
            classify(info(bit_depth=32, sample_rate=96_000, lossless=True)),
            QualityTier.MASTER,
        )

    def test_24_96_is_hires(self) -> None:
        """24bit/96kHz → Hi-Res。"""
        self.assertIs(
            classify(info(bit_depth=24, sample_rate=96_000, lossless=True)),
            QualityTier.HIRES,
        )

    def test_24_176_is_hires_not_master(self) -> None:
        """24bit/176.4kHz 仍是 Hi-Res：采样率 <192k 不许越界成母带级。"""
        self.assertIs(
            classify(info(bit_depth=24, sample_rate=176_400, lossless=True)),
            QualityTier.HIRES,
        )

    def test_24_882_is_hires(self) -> None:
        """24bit/88.2kHz 是 Hi-Res 的下限，不能再往下掉。"""
        self.assertIs(
            classify(info(bit_depth=24, sample_rate=88_200, lossless=True)),
            QualityTier.HIRES,
        )

    def test_16_441_lossless_is_cd(self) -> None:
        """16bit/44.1kHz 无损 → CD 级。"""
        self.assertIs(
            classify(info(bit_depth=16, sample_rate=44_100, lossless=True)),
            QualityTier.CD,
        )

    def test_16_441_lossy_is_not_cd(self) -> None:
        """16bit/44.1kHz 但有损（如 WAV 容器里的 MP3）不能算 CD 级。"""
        result = classify(
            info(bit_depth=16, sample_rate=44_100, lossless=False, bitrate=320_000)
        )
        self.assertIs(result, QualityTier.HIRES_LOSSY)

    def test_16_48_lossless_is_lossless(self) -> None:
        """16bit/48kHz 无损 → 无损（不是 CD，采样率不对）。"""
        self.assertIs(
            classify(info(bit_depth=16, sample_rate=48_000, lossless=True)),
            QualityTier.LOSSLESS,
        )

    def test_24_441_lossless_is_lossless(self) -> None:
        """24bit/44.1kHz 无损 → 无损（位深不对，不算 CD）。"""
        self.assertIs(
            classify(info(bit_depth=24, sample_rate=44_100, lossless=True)),
            QualityTier.LOSSLESS,
        )

    def test_mp3_320_is_high_bitrate_lossy(self) -> None:
        """MP3 320kbps → 高码率有损。"""
        self.assertIs(
            classify(info(fmt="MP3", bit_depth=16, sample_rate=44_100,
                          lossless=False, bitrate=320_000)),
            QualityTier.HIRES_LOSSY,
        )

    def test_mp3_128_is_lossy(self) -> None:
        """MP3 128kbps → 有损。"""
        self.assertIs(
            classify(info(fmt="MP3", bit_depth=16, sample_rate=44_100,
                          lossless=False, bitrate=128_000)),
            QualityTier.LOSSY,
        )

    def test_empty_info_is_unknown(self) -> None:
        """全空 AudioInfo → 未知。"""
        self.assertIs(classify(AudioInfo()), QualityTier.UNKNOWN)

    def test_missing_fields_skipped_not_zero(self) -> None:
        """位深缺失时不能当 0 参与比较（否则 24bit 会被误判成低档）。"""
        # 只有采样率，没有位深：不该进母带/Hi-Res/CD 任何一档
        result = classify(info(sample_rate=192_000, lossless=True))
        self.assertIs(result, QualityTier.LOSSLESS)

    def test_duck_typed_object(self) -> None:
        """鸭子类型：只要属性齐，不需要是 AudioInfo 实例。"""

        class Fake:
            """最小属性集（模拟探测层的中间对象）。"""

            dsd_rate = None
            bit_depth = 24
            sample_rate = 192_000
            lossless = True
            bitrate = None
            fmt = "FLAC"

        self.assertIs(classify(Fake()), QualityTier.MASTER)


class TierTableTest(unittest.TestCase):
    """``TIER_RANK`` / ``TIER_ORDER`` / ``TIER_COLORS`` 的自洽性。"""

    def test_order_covers_all_eleven(self) -> None:
        """``TIER_ORDER`` 必须穷尽 11 档，不多不少。"""
        self.assertEqual(len(TIER_ORDER), 11, f"档位数：{TIER_ORDER}")
        self.assertEqual(set(TIER_ORDER), {t.value for t in QualityTier})

    def test_rank_strictly_descending(self) -> None:
        """``TIER_ORDER`` 由高到低，rank 必须严格递减（不能有并列）。"""
        ranks = [TIER_RANK[tier] for tier in TIER_ORDER]
        for higher, lower in zip(ranks, ranks[1:]):
            self.assertGreater(
                higher, lower, f"rank 未严格递减：{ranks}"
            )

    def test_rank_covers_all_tiers(self) -> None:
        """每个档位都要有权重，否则筛选时会被 ``.get(..., 0)`` 静默降级成未知。"""
        self.assertEqual(len(TIER_RANK), 11)
        for tier in QualityTier:
            self.assertIn(tier.value, TIER_RANK)

    def test_colors_cover_all_tiers(self) -> None:
        """每个档位都要有颜色，且是 ``#rrggbb``。"""
        self.assertEqual(len(TIER_COLORS), 11)
        for tier in QualityTier:
            color = TIER_COLORS[tier.value]
            self.assertRegex(color, r"^#[0-9a-fA-F]{6}$")

    def test_rank_specific_values(self) -> None:
        """规格里定死的几个权重不能漂。"""
        self.assertEqual(TIER_RANK["DSD64"], 80)
        self.assertEqual(TIER_RANK["母带级"], 70)
        self.assertEqual(TIER_RANK["Hi-Res"], 60)
        self.assertEqual(TIER_RANK["CD 级"], 50)
        self.assertEqual(TIER_RANK["无损"], 40)
        self.assertEqual(TIER_RANK["高码率有损"], 30)
        self.assertEqual(TIER_RANK["未知"], 0)


class DsdNativeRateTest(unittest.TestCase):
    """必修 A：``fmt`` / 参数分支要用采样率精确查原生表，不能一律 DSD64。

    ``probe.py`` 的两条路径对同一个数字含义不同（mutagen 原生 vs ffmpeg 原生/8），
    所以修法限定为**精确查表**，不做除法推断 —— 宁可保守低判，也不靠猜把
    DSD64 说成 DSD512。
    """

    def test_dsf_with_native_256_rate(self) -> None:
        """``fmt=DSF`` + 11289600（原生 DSD256）→ DSD256，不是 DSD64。"""
        result = classify(info(fmt="DSF", sample_rate=11_289_600, bit_depth=1))
        self.assertIs(result, QualityTier.DSD256)

    def test_dsf_with_native_64_rate(self) -> None:
        """``fmt=DSF`` + 2822400（原生 DSD64）→ DSD64，原生口径不误判。"""
        result = classify(info(fmt="DSF", sample_rate=2_822_400, bit_depth=1))
        self.assertIs(result, QualityTier.DSD64)

    def test_dff_without_rate_falls_back(self) -> None:
        """``fmt=DFF`` 且无采样率 → 兜底 DSD64（不能抛异常）。"""
        self.assertIs(classify(info(fmt="DFF")), QualityTier.DSD64)

    def test_ffmpeg_style_rate_not_misjudged_as_512(self) -> None:
        """防错档回归：``fmt=DSF`` + 352800。

        352800 在 ffmpeg 口径下代表 DSD64，在原生口径下是 8x（非标准档）。
        两种口径无法从单个数字区分，所以按「精确查原生表，查不到就兜底」
        实现 —— 结果是 DSD64。这条断言守的就是「不许用 /44100 推断」：
        那样算会得到 8 → 仍是 DSD64 看似没事，但同一逻辑套在 2822400 上会
        得到 64，而 ffmpeg 口径下 2822400 其实是 DSD512，会降 3 档。
        """
        result = classify(info(fmt="DSF", sample_rate=352_800, bit_depth=1))
        self.assertIs(result, QualityTier.DSD64)


class DsdDecimalRateTest(unittest.TestCase):
    """必修 B：``dsd_rate`` 带小数时不能 ``int()`` 截断。

    ``probe.py:91`` 的兜底是 ``f"{sample_rate/44100:g}xDSD"``，采样率不是
    44100 整数倍时会产出 ``"253.968xDSD"``。``int()`` 向下取整与档位判据
    （``>=`` 上取整语义）方向相反，差一点点就掉档。
    """

    def test_decimal_253_points_968_is_dsd256(self) -> None:
        """``253.968xDSD`` → DSD256（int 截断会掉成 DSD128）。"""
        self.assertIs(classify(info(dsd_rate="253.968xDSD")), QualityTier.DSD256)

    def test_decimal_510_points_204_is_dsd512(self) -> None:
        """``510.204xDSD`` → DSD512（int 截断会掉成 DSD256）。"""
        self.assertIs(classify(info(dsd_rate="510.204xDSD")), QualityTier.DSD512)


class TableColumnTest(unittest.TestCase):
    """列表层：第 15 列（index 14）能挂上档位并参与筛选。"""

    @classmethod
    def setUpClass(cls) -> None:
        """只需一个 ``QApplication``（Qt 一个进程只允许一个）。"""
        cls.app = app()

    def _model_proxy(self, tracks: list[Track]):
        """建 model + proxy（不起 QTableView，只验模型契约）。"""
        from seqaudio.ui.track_model import TrackFilterProxy, TrackTableModel

        model = TrackTableModel(tracks)
        proxy = TrackFilterProxy()
        proxy.setSourceModel(model)
        return model, proxy

    def test_column_count_and_header(self) -> None:
        """列数 15，第 15 列表头是「音质」，且它必须是**追加**在末尾。"""
        from seqaudio.ui.track_model import COLUMNS

        self.assertEqual(len(COLUMNS), 15, f"列数应为 15，实际 {len(COLUMNS)}")
        model, _proxy = self._model_proxy([])
        self.assertEqual(model.columnCount(), 15)
        from PySide6.QtCore import Qt

        self.assertEqual(model.headerData(14, Qt.Horizontal), "音质")

    def test_getter_survives_empty_info(self) -> None:
        """取值函数对全空 info 不抛异常（返回「未知」）。"""
        from PySide6.QtCore import Qt

        empty = Track(Path("D:/fake/empty.flac"))
        model, _proxy = self._model_proxy([empty])
        value = model.data(model.index(0, 14), Qt.DisplayRole)
        self.assertEqual(value, "未知")

    def test_tier_filter_master_excludes_cd(self) -> None:
        """``set_tier_filter("master")`` 必须把 CD 级曲目筛掉。"""
        dsd = Track(Path("D:/fake/a.dsf"))
        dsd.info = info(dsd_rate="DSD128", lossless=True)
        master = Track(Path("D:/fake/b.flac"))
        master.info = info(bit_depth=24, sample_rate=192_000, lossless=True)
        cd = Track(Path("D:/fake/c.flac"))
        cd.info = info(bit_depth=16, sample_rate=44_100, lossless=True)
        lossy = Track(Path("D:/fake/d.mp3"))
        lossy.info = info(fmt="MP3", bit_depth=16, sample_rate=44_100,
                          lossless=False, bitrate=128_000)

        _model, proxy = self._model_proxy([dsd, master, cd, lossy])
        self.assertEqual(proxy.rowCount(), 4, "未筛选时应看到全部 4 行")

        proxy.set_tier_filter("master")
        self.assertEqual(proxy.rowCount(), 2, "母带级及以上应只剩 DSD + 母带")

        proxy.set_tier_filter("dsd")
        self.assertEqual(proxy.rowCount(), 1, "仅 DSD 应只剩 1 行")

        proxy.set_tier_filter("lossy")
        self.assertEqual(proxy.rowCount(), 1, "仅有损应只剩 MP3 一行")

        proxy.set_tier_filter("all")
        self.assertEqual(proxy.rowCount(), 4, "切回全部应恢复 4 行")

    def test_tier_filter_lossy_excludes_unknown(self) -> None:
        """「仅有损」**不能**把「未知」行纳进来（反向比较的经典坑）。

        「未知」的 ``TIER_RANK`` 是 0，若把它写成 ``rank < 有损门槛``，
        未探测行会全部混进「仅有损」—— 而用户选这一档是想找出该替换的低质量
        文件，混进「连 fmt 都还没有」的行纯属误导。其它几档是「及以上」，
        空行天然被排除；只有这一档是反向集合，所以必须逐档显式匹配。
        """
        from PySide6.QtCore import Qt

        unknown = Track(Path("D:/fake/e.unknown"))
        self.assertIs(unknown.info.tier, QualityTier.UNKNOWN.value)
        hi_lossy = Track(Path("D:/fake/f.mp3"))
        hi_lossy.info = info(fmt="MP3", bit_depth=16, sample_rate=44_100,
                             lossless=False, bitrate=320_000)
        lossy = Track(Path("D:/fake/g.mp3"))
        lossy.info = info(fmt="MP3", bit_depth=16, sample_rate=44_100,
                          lossless=False, bitrate=128_000)
        lossless = Track(Path("D:/fake/h.flac"))
        lossless.info = info(fmt="FLAC", bit_depth=16, sample_rate=44_100,
                             lossless=True)

        _model, proxy = self._model_proxy([unknown, hi_lossy, lossy, lossless])
        proxy.set_tier_filter("lossy")
        kept = {
            proxy.data(proxy.index(row, 0), Qt.DisplayRole) for row in range(proxy.rowCount())
        }
        self.assertEqual(proxy.rowCount(), 2, f"仅有损应是 2 行，实际 {sorted(kept)}")
        self.assertNotIn("e.unknown", kept, "「未知」行不得进入「仅有损」")
        self.assertNotIn("h.flac", kept, "无损行不得进入「仅有损」")


class FilterRowLayoutTest(unittest.TestCase):
    """布局回归：加了音质下拉之后，筛选行不能把搜索框挤没。

    守的是这次改动引入过的真实回退 —— 音质下拉按 ``AdjustToContents`` 撑到
    164~296px，把当时唯一弹性的搜索框压到 56px（连占位提示都显示不全）。
    没有这条测试，下次再加一个筛选控件会静默重演。

    共用**一个**窗口：``MainWindow`` 构造一次要几百毫秒（建表格、绑引擎、
    装事件过滤器），四个用例各建一个会让本文件从 0.3s 涨到 100s 以上。
    收尾必须走 ``test_ui_adaptive`` 那套完整流程 —— 直接 ``close()`` 会弹
    「有未保存的参数」模态框把测试挂死（实测超时 2 分钟）。
    """

    @classmethod
    def setUpClass(cls) -> None:
        """建一个共用窗口，并把密度固定成 1080P 真机的 0.88。"""
        from seqaudio.core.config import Settings
        from seqaudio.ui import density
        from seqaudio.ui.main_window import MainWindow

        cls.app = app()
        # 密度缩放在真机 1080P 上会设成 0.88，测试里固定同值，
        # 否则断言基线会随运行环境的屏幕高度漂移。
        density.set_scale(0.88)
        cls.window = MainWindow(Settings())
        cls.window.show()
        cls.app.processEvents()

    @classmethod
    def tearDownClass(cls) -> None:
        """按 test_ui_adaptive 的方式收尾：绕开模态框，摘过滤器再销毁。"""
        from unittest.mock import patch

        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QCloseEvent

        cls.window.settings.ui_close_action = "quit"
        with patch.object(cls.window.settings_panel, "is_dirty", return_value=False):
            cls.window.closeEvent(QCloseEvent())
        try:
            cls.window.player_bridge.shutdown()
        except Exception:  # noqa: BLE001 - 收尾失败不该让用例结果变红
            pass
        try:
            cls.window.detach_global_event_filter()
        except Exception:  # noqa: BLE001
            pass
        cls.window.hide()
        cls.window.deleteLater()
        cls.app.sendPostedEvents(None, QEvent.DeferredDelete)
        cls.app.processEvents()

    def setUp(self) -> None:
        """回到中文 + 1420 宽，再把窗口调成 1040 让布局落定。"""
        self.window.apply_language("zh_CN")
        self._resize(1040)

    def _resize(self, width: int) -> None:
        """改宽并连刷几拍：``_fit_filter_row`` 的判定依赖稳定的几何。"""
        self.window.resize(width, 768)
        for _ in range(4):
            self.app.processEvents()
            self.window._fit_filter_row()

    def test_search_box_keeps_width_at_min_window(self) -> None:
        """1040 最小宽下搜索框 >= 260px（中文，最宽松的语言）。"""
        self.assertGreaterEqual(
            self.window.search_edit.width(), 260,
            f"搜索框被挤到 {self.window.search_edit.width()}px（应 >= 260）",
        )

    def test_search_box_keeps_width_in_longest_locale(self) -> None:
        """德语（最长译文）在 1040 下同样 >= 260px。

        复选框在窄窗会自动降级成「只有方框 + tooltip」，所以长译文不会
        再吃掉搜索框的宽度。
        """
        self.window.apply_language("de")
        self._resize(1040)
        self.assertGreaterEqual(
            self.window.search_edit.width(), 260,
            f"德语下搜索框只有 {self.window.search_edit.width()}px（应 >= 260）",
        )

    def test_filter_row_single_line_without_overlap(self) -> None:
        """五个控件仍排在同一行（垂直中心一致）且水平不重叠。"""
        items = [
            ("search", self.window.search_edit),
            ("lossless", self.window.lossless_check),
            ("problems", self.window.problems_check),
            ("spec", self.window.spec_combo),
            ("tier", self.window.tier_combo),
        ]
        # 单行：垂直中心跨度不超过 8px（复选框 17px、下拉 34px，中心仍对齐）
        centers = [c.y() + c.height() / 2 for _, c in items]
        self.assertLessEqual(
            max(centers) - min(centers), 8,
            f"控件不在同一行：中心跨度 {max(centers) - min(centers)}px",
        )
        # 不重叠：按左边界排序后，前一个的右边界不得越过下一个的左边界
        spans = sorted((c.x(), c.x() + c.width(), n) for n, c in items)
        for left, right in zip(spans, spans[1:]):
            self.assertLessEqual(
                left[1], right[0],
                f"{left[2]} 与 {right[2]} 重叠 {left[1] - right[0]}px",
            )

    def test_combo_width_is_capped(self) -> None:
        """两个下拉的宽度必须被夹在 140 以内（否则长译文会吞掉整行）。"""
        self._resize(1420)
        for code in ("zh_CN", "fr", "de", "ru"):
            self.window.apply_language(code)
            self.app.processEvents()
            for combo, name in (
                (self.window.spec_combo, "spec_combo"),
                (self.window.tier_combo, "tier_combo"),
            ):
                self.assertLessEqual(
                    combo.width(), 140,
                    f"{code} 下 {name} 宽 {combo.width()}px（应 <= 140）",
                )


class OverflowSafetyTest(unittest.TestCase):
    """``float('inf')`` / ``float('-inf')`` 不得让 ``classify`` 抛 OverflowError。

    四处 ``int(...)`` 转换的 ``except`` 必须包含 ``OverflowError``：真实探针链路
    虽不可达，但外部数据或模糊测试传入无穷大时，整张表的绘制/筛选不能崩。
    """

    def test_infinite_bits_and_rate(self) -> None:
        """位深、采样率为 ±inf：不抛异常，归入「未知」或安全兜底「有损」。"""
        for bits, rate in (
            (float("inf"), float("inf")),
            (float("-inf"), 44_100),
            (24, float("inf")),
            (float("inf"), 192_000),
        ):
            with self.subTest(bits=bits, rate=rate):
                self.assertIn(
                    classify(info(bit_depth=bits, sample_rate=rate)),
                    (QualityTier.UNKNOWN, QualityTier.LOSSY),
                )

    def test_infinite_dsd_params(self) -> None:
        """DSD 判据路径上的 ±inf：不抛异常，按 DSD64 兜底或安全兜底。"""
        self.assertIs(
            classify(info(fmt="DSF", sample_rate=float("inf"))),
            QualityTier.DSD64,
        )
        self.assertIn(
            classify(info(bit_depth=1, sample_rate=float("inf"))),
            (QualityTier.UNKNOWN, QualityTier.LOSSY),
        )
        self.assertIn(
            classify(info(bit_depth=float("-inf"), sample_rate=float("inf"))),
            (QualityTier.UNKNOWN, QualityTier.LOSSY),
        )

    def test_infinite_bitrate(self) -> None:
        """码率为 ±inf：不抛异常，安全落到 LOSSY 兜底。"""
        self.assertIs(
            classify(info(fmt="MP3", bitrate=float("inf"))),
            QualityTier.LOSSY,
        )
        self.assertIs(
            classify(info(fmt="MP3", bitrate=float("-inf"))),
            QualityTier.LOSSY,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
