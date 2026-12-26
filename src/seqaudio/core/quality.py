"""音质档位：把音频技术参数归档成 11 个人能读懂的档位。

**只在软件内展示与筛选**，绝不写进音频文件标签，也不做音色/频谱分析 ——
这里只读 ``AudioInfo`` 已有的字段做纯算术，不解码、不读文件、不依赖 Qt，
所以可以直接单测。

为什么要细分到 11 档
------------------
用户抱怨「无损/有损」二分太粗：一个 16/44.1 的 FLAC 和一个 24/192 的母带在
列表里长得一模一样，DSD 又因为 ``bit_depth=1`` 被归进「有损」。细化到
DSD512 → 未知 共 11 档之后，一眼就能看出「这张该不该留」。

档位判据的优先级
----------------
DSD 分支必须在 PCM 分支**之前**返回：DSD 是 1-bit 采样，``bit_depth==1``
如果落进 PCM 分支会被判成「有损」，与事实完全相反。
"""

from __future__ import annotations

import enum
import re

#: 缓存用不到，但正则要重复用，提到模块级避免每次 ``classify`` 重新编译。
#:
#: 小数部分是必须的：``probe.py`` 的兜底写法是 ``f"{sample_rate / 44100:g}xDSD"``，
#: 采样率不是 44100 的整数倍时会带小数（如 ``"253.968xDSD"``）。只认 ``\d+``
#: 会在小数点处截断，而截断方向（向下）与档位判据（``>=`` 向上取）正好相反，
#: 凡是「差一点点」的都会掉一档。
_DSD_DIGITS = re.compile(r"(\d+(?:\.\d+)?)")

#: 标准 DSD 倍数。``_tier_of_dsd_rate`` 用它做「就近吸附」。
_DSD_STANDARD_MULTIPLES: tuple[int, ...] = (64, 128, 256, 512)

#: 吸附容差（相对误差）。5% 足够吸收 ``/44100`` 的浮点与取整噪声
#: （``253.968`` 离 ``256`` 差 0.8%，``510.204`` 离 ``512`` 差 0.35%），
#: 又不会把 ``32xDSD`` 这种真·低档（离 64 差 50%）吸到 DSD64 以上。
_DSD_SNAP_TOLERANCE = 0.05

#: **原生** DSD 采样率 -> 倍数。仅供 ``_is_dsd`` 精确查表，**禁止做除法推断**。
#:
#: 为什么是查表而不是 ``rate // 44100``
#: ------------------------------------
#: ``probe.py`` 两条路径给出的采样率口径不同：mutagen 走 ``DSD_RATES`` 是**原生频率**
#: （DSD64 = 2822400），ffmpeg 走 ``_DSD_RATE_TABLE`` 是**原生/8**（DSD64 = 352800，
#: DSD512 = 2822400）。同一个数字在两条路径下代表**不同档位** —— 2822400 在原生口径
#: 是 DSD64，在 ffmpeg 口径是 DSD512。任何除法推断（含 ``/44100``）都会在其中一端
#: 判错，且错误方向是「把顶级档说成最低档」这种最伤人的一种。
#:
#: 所以这里只做精确命中：命中就给准确倍数，不命中（如 ffmpeg 口径的 352800 /
#: 705600 / 1411200）一律返回 ``None``，由 ``classify`` 按 DSD64 兜底 —— 宁可保守
#: 低判，也不靠猜把一张 DSD64 说成 DSD512。注意 ffmpeg 路径一旦命中
#: ``_DSD_RATE_TABLE`` 就会**同时**填上 ``dsd_rate``，根本走不到这条查表分支。
_DSD_NATIVE_MULTIPLE: dict[int, int] = {
    2_822_400: 64,
    5_644_800: 128,
    11_289_600: 256,
    22_579_200: 512,
}


class QualityTier(str, enum.Enum):
    """音质档位（值是简体中文，同时充当 i18n 键）。

    继承 ``str`` 是刻意的：调用方（模型列、筛选比较、JSON 落盘）都可以当成
    普通字符串用，不需要 ``.value`` 转换。
    """

    DSD512 = "DSD512"
    DSD256 = "DSD256"
    DSD128 = "DSD128"
    DSD64 = "DSD64"
    MASTER = "母带级"
    HIRES = "Hi-Res"
    CD = "CD 级"
    LOSSLESS = "无损"
    HIRES_LOSSY = "高码率有损"
    LOSSY = "有损"
    UNKNOWN = "未知"


#: 档位 -> 排序权重。数字越大档位越高，供「该档及以上」筛选做比较。
#:
#: 为什么不用枚举顺序：枚举顺序是声明顺序，一旦有人插入新档位（比如将来加
#: 「MQA」）就会把既有权重整体挪位；显式数字表让权重的变化成为一次**可见的**
#: 决定，而不是隐式的副产物。
TIER_RANK: dict[str, int] = {
    QualityTier.DSD512.value: 110,
    QualityTier.DSD256.value: 100,
    QualityTier.DSD128.value: 90,
    QualityTier.DSD64.value: 80,
    QualityTier.MASTER.value: 70,
    QualityTier.HIRES.value: 60,
    QualityTier.CD.value: 50,
    QualityTier.LOSSLESS.value: 40,
    QualityTier.HIRES_LOSSY.value: 30,
    QualityTier.LOSSY.value: 20,
    QualityTier.UNKNOWN.value: 0,
}


#: 档位 -> 列表着色（十六进制）。沿用主题状态色的色相，切主题时不至于突兀。
#:
#: 高档位偏紫/蓝（"稀有"），CD 与无损偏绿（"踏实"），有损偏灰黄（"将就"）。
#: delegate/模型只取色值，不关心语义名 —— 颜色本身是给人看的最后一层提示。
TIER_COLORS: dict[str, str] = {
    QualityTier.DSD512.value: "#d2a8ff",
    QualityTier.DSD256.value: "#b392f0",
    QualityTier.DSD128.value: "#a371f7",
    QualityTier.DSD64.value: "#8957e5",
    QualityTier.MASTER.value: "#58a6ff",
    QualityTier.HIRES.value: "#79c0ff",
    QualityTier.CD.value: "#3fb950",
    QualityTier.LOSSLESS.value: "#56d364",
    QualityTier.HIRES_LOSSY.value: "#d29922",
    QualityTier.LOSSY.value: "#8b949e",
    QualityTier.UNKNOWN.value: "#6e7681",
}


#: 从高到低排列，供下拉枚举与「读一遍就知道档位序列」的用途。
TIER_ORDER: tuple[str, ...] = (
    QualityTier.DSD512.value,
    QualityTier.DSD256.value,
    QualityTier.DSD128.value,
    QualityTier.DSD64.value,
    QualityTier.MASTER.value,
    QualityTier.HIRES.value,
    QualityTier.CD.value,
    QualityTier.LOSSLESS.value,
    QualityTier.HIRES_LOSSY.value,
    QualityTier.LOSSY.value,
    QualityTier.UNKNOWN.value,
)

#: PCM「母带级」的两条判据：(最低位深, 最低采样率)。
#:
#: 第一条 24bit/192k 是行业里公认的母带交付规格；第二条 32bit/88.2k 是
#: 32bit 浮点工程的常见形态 —— 位深更高时采样率门槛可以低一档，因为动态范围
#: 的那部分余量已经由位深给了。
_MASTER_RULES: tuple[tuple[int, int], ...] = ((24, 192_000), (32, 88_200))

#: Hi-Res 门槛：24bit 且采样率高于 CD 的 44.1k 一倍以上。
_HIRES_BITS = 24
_HIRES_RATE = 88_200

#: CD 的精确规格。位深与采样率**都必须相等**：16/48 不是 CD，24/44.1 也不是。
_CD_BITS = 16
_CD_RATE = 44_100

#: 「高码率有损」的门槛（bps）。256k 是多数平台上「高音质」档的起点。
_HI_BITRATE = 256_000

#: 只体现在参数上的 DSD 判据：DSD 是 1-bit，且采样率至少 352.8k（DSD64 的
#: 低档记录值）。与 ``ui/track_model.py`` 里规格筛选的口径保持一致。
_DSD_BITS = 1
_DSD_MIN_RATE = 352_800


def _dsd_rate_number(text: str | None) -> int | None:
    """从 DSD 速率描述里抽出倍数（``"DSD128"`` / ``"128xDSD"`` → ``128``）。

    为什么不能只认一种写法
    ----------------------
    ``probe.py`` 有两条路径给出 ``dsd_rate``：

    * 查 ``DSD_RATES`` 表 → ``"DSD64"``；
    * 采样率 > 3 MHz 时的兜底 → ``f"{sample_rate / 44100:g}xDSD"`` → ``"64xDSD"``。

    两种写法在真实文件上都出现过，所以一律用正则抽第一段数字，不按前后缀匹配。

    为什么要 ``round`` 而不是 ``int``
    ---------------------------------
    兜底写法可能带小数：采样率不是 44100 的整数倍时 ``:g`` 会输出
    ``"253.968xDSD"``。``int()`` 向下取整，而 ``_tier_of_dsd_rate`` 的判据是
    ``>=``（向上取整语义），两者方向相反 —— 253.968 会掉成 128（应 256）、
    510.204 会掉成 256（应 512）。``round`` 与判据同向，两处都对。

    Args:
        text: ``info.dsd_rate`` 的原始值，可能为 ``None`` 或空串。

    Returns:
        抽出的倍数；抽不出数字时返回 ``None``（由调用方按 DSD64 兜底）。
    """
    if not text:
        return None
    match = _DSD_DIGITS.search(str(text))
    if match is None:
        return None
    try:
        return int(round(float(match.group(1))))
    except (TypeError, ValueError):
        return None


def _tier_of_dsd_rate(number: int | float) -> str:
    """把 DSD 倍数折成具体档位（``64`` 以下一律算 DSD64）。

    带小数的倍数（``253.968``）先就近吸附到标准倍数再比较，这样
    ``253.968 → 256 → DSD256``、``510.204 → 512 → DSD512``，
    而不是因为差 2 就掉档。

    Args:
        number: ``_dsd_rate_number`` 抽出的倍数（可能是 round 后的整数，
            也可能由内部直接传入的浮点）。

    Returns:
        对应档位的 value 字符串。
    """
    try:
        value = float(number)
    except (TypeError, ValueError):
        return QualityTier.DSD64.value
    if value <= 0:
        return QualityTier.DSD64.value
    # 就近吸附：取相对误差最小的标准倍数，误差在容差内才采用。
    best = _DSD_STANDARD_MULTIPLES[0]
    best_error = abs(value - best) / best
    for candidate in _DSD_STANDARD_MULTIPLES[1:]:
        error = abs(value - candidate) / candidate
        if error < best_error:
            best, best_error = candidate, error
    multiple = best if best_error <= _DSD_SNAP_TOLERANCE else round(value)

    if multiple >= 512:
        return QualityTier.DSD512.value
    if multiple >= 256:
        return QualityTier.DSD256.value
    if multiple >= 128:
        return QualityTier.DSD128.value
    return QualityTier.DSD64.value


def _native_dsd_multiple(rate: int | None) -> int | None:
    """把**原生口径**的 DSD 采样率换成倍数；不是标准原生频率时返回 ``None``。

    只做精确查表，不做除法：见 ``_DSD_NATIVE_MULTIPLE`` 的注释（ffmpeg 口径与
    mutagen 口径对同一个数字含义不同，除法推断必然在某一端判错）。

    Args:
        rate: ``info.sample_rate``，可能为 ``None`` 或非数字。

    Returns:
        ``64`` / ``128`` / ``256`` / ``512``，或 ``None``（非标准值）。
    """
    if rate is None:
        return None
    try:
        rate_i = int(rate)
    except (TypeError, ValueError, OverflowError):
        # float('inf') / float('-inf') 转 int 时抛 OverflowError：非标准采样率，
        # 与 None / 非法字符串同样按「查不到」处理，绝不把整张表的绘制打断。
        return None
    return _DSD_NATIVE_MULTIPLE.get(rate_i)


def _is_dsd(info) -> tuple[bool, int | None]:
    """判断是否 DSD，并给出倍数（若可解析）。

    三条来源都算 DSD，与 ``ui/track_model.py`` 的规格筛选口径一致：

    1. ``dsd_rate`` 非空（``"DSD64"`` / ``"64xDSD"`` 两种写法都认）；
    2. ``fmt`` 是 ``DSF`` / ``DFF``（容器本身就是 DSD，参数可能没填全）；
    3. ``bit_depth == 1`` 且 ``sample_rate >= 352800``（只体现在参数上的 DSD）。

    2、3 两条在返回 ``True`` 时会先试着从 ``sample_rate`` 精确查表推出倍数，
    查不到才给 ``None``（由 ``classify`` 按 DSD64 兜底）。**不做除法推断**：
    ``sample_rate`` 有 ffmpeg（原生/8）与 mutagen（原生）两种口径，除法会在
    其中一端把档位算错，而这类错误的方向恰好是「DSD512 说成 DSD64」。

    Args:
        info: 任何带 ``dsd_rate`` / ``bit_depth`` / ``sample_rate`` / ``fmt``
            属性的对象（鸭子类型，不要求是 ``AudioInfo``）。

    Returns:
        ``(是否 DSD, 倍数或 None)``。
    """
    raw_rate = getattr(info, "dsd_rate", None)
    if raw_rate:
        return True, _dsd_rate_number(raw_rate)
    bits = getattr(info, "bit_depth", None)
    rate = getattr(info, "sample_rate", None)
    fmt = str(getattr(info, "fmt", "") or "").strip().upper()
    if fmt in ("DSF", "DFF"):
        # 容器是 DSD：倍数只能靠采样率猜，且只认原生频率表的精确命中。
        # DSF 的 sample_rate 由 mutagen 填原生频率（11289600 等），能命中；
        # 只有 fmt 没有参数时返回 None，由调用方按 DSD64 兜底。
        return True, _native_dsd_multiple(rate)
    if bits is not None and rate is not None:
        try:
            if int(bits) == _DSD_BITS and int(rate) >= _DSD_MIN_RATE:
                # 这条分支的 rate 一定 ≥ 352800，但 352800 在原生口径下是 8x
                # （非标准档），在 ffmpeg 口径下才是 DSD64 —— 歧义无法消解，
                # 所以仍然只认原生表的精确命中，其余交给 DSD64 兜底。
                return True, _native_dsd_multiple(rate)
        except (TypeError, ValueError, OverflowError):
            return False, None
    return False, None


def classify(info) -> QualityTier:
    """按音频技术参数归档出音质档位（纯计算，不抛异常）。

    判据顺序（**不能调换**）：

    1. DSD —— 必须先于 PCM，否则 ``bit_depth == 1`` 会掉进「有损」；
    2. 母带级 / Hi-Res —— 需要位深与采样率**都**已知，缺一个就跳过这条判据
       （不是当 0 参与比较：``None >= 24`` 在 Python 3 里直接抛 TypeError，
       而当 0 处理会把「不知道」误判成「很低」）；
    3. CD 级 —— 精确 16/44.1 且无损；
    4. 无损 / 高码率有损 / 有损 —— 兜底的码率与无损标志；
    5. 未知 —— 什么判据都没有时。

    Args:
        info: 带 ``dsd_rate`` / ``bit_depth`` / ``sample_rate`` / ``lossless``
            / ``bitrate`` / ``fmt`` 属性的对象；缺失的属性按 ``None`` 处理。

    Returns:
        对应的 ``QualityTier``。
    """
    is_dsd, dsd_multiple = _is_dsd(info)
    if is_dsd:
        # 倍数抽不出（如只有 fmt=DSF）时按最低档处理：宁可低估，也不要凭猜
        # 把一张 DSD 说成 DSD512。
        return QualityTier(
            _tier_of_dsd_rate(dsd_multiple if dsd_multiple is not None else 64)
        )

    bits = getattr(info, "bit_depth", None)
    rate = getattr(info, "sample_rate", None)
    lossless = bool(getattr(info, "lossless", False))
    bitrate = getattr(info, "bitrate", None)

    # ---- PCM：高规格档位（需要位深与采样率都已知）----
    if bits is not None and rate is not None:
        try:
            bits_i, rate_i = int(bits), int(rate)
        except (TypeError, ValueError, OverflowError):
            # 类型坏掉（字符串 "24"? 能转；"abc" 不能；inf 转 int 抛 OverflowError）
            # 就当这两条判据都不存在，
            # 落到下面的无损/有损兜底 —— 宁可按低档显示，也不要抛异常把整张表
            # 的绘制打断（``data()`` 里虽然有 try，但筛选路径没有）。
            bits_i = None
            rate_i = None
        if bits_i is not None and rate_i is not None:
            for min_bits, min_rate in _MASTER_RULES:
                if bits_i >= min_bits and rate_i >= min_rate:
                    return QualityTier.MASTER
            if bits_i >= _HIRES_BITS and rate_i >= _HIRES_RATE:
                return QualityTier.HIRES
            if (
                bits_i == _CD_BITS
                and rate_i == _CD_RATE
                and lossless
            ):
                return QualityTier.CD

    # ---- PCM：无损 / 有损兜底 ----
    if lossless:
        return QualityTier.LOSSLESS

    fmt = str(getattr(info, "fmt", "") or "").strip()
    if bits is None and rate is None and bitrate is None and not fmt:
        # 一个判据都没有 —— 连格式都是空的。此时说「有损」是编造：
        # ``lossless`` 的 False 只是 dataclass 默认值，不是探测结论。
        return QualityTier.UNKNOWN

    if bitrate is None:
        # 有格式/位深/采样率但码率未知：仍然归「有损」。这是规格里写明的
        # 「bitrate<256000 或未知」，比落到「未知」更贴近事实（未知档是留给
        # 连格式都没有的空行的）。
        return QualityTier.LOSSY

    try:
        bitrate_i = int(bitrate)
    except (TypeError, ValueError, OverflowError):
        return QualityTier.LOSSY
    if bitrate_i >= _HI_BITRATE:
        return QualityTier.HIRES_LOSSY
    return QualityTier.LOSSY
