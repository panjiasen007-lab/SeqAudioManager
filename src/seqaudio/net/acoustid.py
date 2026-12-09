"""AcoustID 音频指纹查库（P0-4）。

为什么必须依赖外部 ``fpcalc.exe`` 而不能用随包 ffmpeg
----------------------------------------------------
chromaprint 是 ffmpeg 的**可选**组件，本项目随包的 ``imageio_ffmpeg`` 构建里
``-muxers`` / ``-encoders`` / ``-decoders`` 三张表都没有 chromaprint，所以
「用现有 ffmpeg 零体积实现指纹」这条路不存在（已实测确认）。按 v1.9.0 计划
§6 R3 走 B 方案：**用户自备 ``fpcalc.exe`` 放进 ``data/tools/``，缺失时功能
置灰**。这样包体积零增长，也不需要为可选功能背上分发第三方二进制的许可负担。

分层契约：本模块属于 ``net`` 层，**不得** import ``ui``（不认识 i18n）或
``player``。下面几条错误文案是模块级常量，UI 拿到异常后自行决定展示方式 ——
让 net 层去查 i18n 会把「网络层」和「界面语言」绑死，命令行/批处理调用方
也就没法用了。
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from ..core import paths
from .http import HttpClient, NetworkError

log = logging.getLogger(__name__)

#: fpcalc 可执行文件名（Windows 带 .exe，其它平台无后缀）。
#:
#: 为什么按文件名找而不是写死绝对路径：用户可以把它丢进 ``data/tools/``
#: （便携优先），也可以自己装进系统 PATH，两种都该能用 —— 愿意自己装工具的人
#: 不该被迫再去设置面板里指一遍路径。
FPCalc_NAMES = ("fpcalc.exe", "fpcalc")

#: AcoustID Web API 端点。API key 作为查询参数传，**不**拼进 URL 常量：
#: 把 key 写进模块常量会让它出现在日志、异常栈、崩溃报告里。
ACOUSTID_ENDPOINT = "https://api.acoustid.org/v2/lookup"

#: AcoustID 官方限流是 3 次/秒，取 0.34 s 留一点余量。
MIN_INTERVAL = 0.34

#: 计算指纹时截取的秒数。
#:
#: 为什么不是整首：AcoustID 靠前两分钟就足以判定「同一录音」，取全长只会让
#: 万级曲库的扫描时间成倍增长，而识别率几乎不变。
FINGERPRINT_SECONDS = 120

#: 几种失败要分开表达，因为用户下一步动作完全不同：
#: 没 key → 去设置填；429 → 等一会儿；key 无效 → 换 key；网络 → 检查连接。
#: 合成一条「查询失败」等于让用户自己去猜哪里错了。
ACOUSTID_NO_KEY = "未配置 AcoustID API Key。请在设置 → 元数据 中填入后重试。"
ACOUSTID_RATE_LIMITED = "AcoustID 请求过于频繁，请稍后再试。"
ACOUSTID_KEY_INVALID = "AcoustID API Key 无效，请到 acoustid.org 重新申请。"
ACOUSTID_NETWORK = "无法连接 AcoustID 服务，请检查网络后重试。"

#: 服务连上了、回了错误，但不是 key 问题。
#:
#: 为什么不能沿用 ``ACOUSTID_NETWORK``：「无法连接」会把用户引去查网络和 DNS，
#: 而这时的真相是服务端回了异常。两条文案的下一步动作完全不同 —— 这条指向
#: 「稍后重试」，那条指向「检查网络」。
ACOUSTID_SERVICE_ERROR = "AcoustID 服务返回异常，请稍后重试。"


class AcoustIdError(Exception):
    """AcoustID 查询失败（``str(exc)`` 已是可直接展示的中文文案）。"""


@dataclass
class Fingerprint:
    """一条文件的指纹结果。"""

    duration: float
    fingerprint: str


@dataclass
class AcoustIdMatch:
    """AcoustID 返回的一条匹配。

    ``recording_id`` 是后续查 MusicBrainz 的入口；``score`` 是 AcoustID 给的
    0~1 置信度，调用方按它排序/卡阈值，本模块不做业务判断。
    """

    recording_id: str
    score: float
    title: str = ""
    artist: str = ""


def _fpcalc_candidates() -> list[Path]:
    """按产品约定的优先顺序列出候选 fpcalc 路径（不保证存在）。

    顺序是产品决策：``data/tools/`` 优先于系统 PATH。便携版用户把文件丢进
    程序目录就该生效，不该被机器上另一份老版本 fpcalc 抢走 —— 版本不一致时
    指纹算法的差异会直接表现为「识别不出来」，那种问题极难归因。
    """
    tools = paths.data_dir() / "tools"
    return [tools / name for name in FPCalc_NAMES]


def find_fpcalc(settings: Any = None) -> Optional[Path]:
    """定位 fpcalc，找不到返回 ``None``。

    搜索顺序：``data_dir()/tools/fpcalc.exe`` → 系统 PATH。

    ``settings`` 参数本期不用，但签名先留出来：「用户自定义路径」是下一版
    既定需求，提前占位可以避免以后改签名波及所有调用方（包括 UI 与测试）。
    """
    del settings  # 预留：自定义路径尚未实现
    for candidate in _fpcalc_candidates():
        if candidate.is_file():
            return candidate
    for name in FPCalc_NAMES:
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


def available(settings: Any = None) -> bool:
    """指纹能力是否可用（能定位到 fpcalc）。UI 据此置灰入口。"""
    return find_fpcalc(settings) is not None


def fingerprint_file(path: Path, *, timeout: float = 30.0) -> Optional[Fingerprint]:
    """调 fpcalc 算指纹，任何失败都返回 ``None``（不抛）。

    命令形态 ``fpcalc -json -length <秒> <path>``。用 ``-json`` 而不是默认的
    ``DURATION=..\\nFINGERPRINT=..`` 裸文本：后者靠换行与等号切分，文件名里
    出现等号/换行时就会解析错，而那种错会伪装成「这首识别不出来」。

    为什么一定要 ``timeout``：fpcalc 遇到损坏或不支持的容器会挂住不退，
    没有超时会让整个批处理卡死在一条坏文件上 —— 一条坏文件拖死万首曲库，
    是完全不可接受的失败模式。

    编码固定 UTF-8 + ``errors="replace"``：中文路径在非中文 locale 的 Windows
    上可能输出非 UTF-8 字节，硬解会抛 ``UnicodeDecodeError``，而那时我们只想
    知道「这次没拿到指纹」。
    """
    exe = find_fpcalc()
    if exe is None:
        log.info("未找到 fpcalc，无法计算指纹：%s", path)
        return None
    command = [str(exe), "-json", "-length", str(FINGERPRINT_SECONDS), str(path)]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        # OSError 覆盖「文件不存在/无执行权限/被杀软拦下」这几种，它们对调用方
        # 是同一件事：这次没指纹，跳过这首继续。
        log.info("fpcalc 执行失败（%s）：%s", path, exc)
        return None
    if completed.returncode != 0:
        log.info("fpcalc 退出码 %s（%s）：%s",
                 completed.returncode, path, (completed.stderr or "").strip()[:200])
        return None
    try:
        payload = json.loads((completed.stdout or "").strip())
    except (json.JSONDecodeError, ValueError):
        log.info("fpcalc 输出不是合法 JSON（%s）", path)
        return None
    if not isinstance(payload, dict):
        return None
    fingerprint = payload.get("fingerprint")
    duration = payload.get("duration")
    if not isinstance(fingerprint, str) or not fingerprint:
        log.info("fpcalc 输出缺少指纹串（%s）", path)
        return None
    try:
        duration_value = float(duration)
    except (TypeError, ValueError):
        log.info("fpcalc 输出的时长不是数字（%s）：%r", path, duration)
        return None
    return Fingerprint(duration=duration_value, fingerprint=fingerprint)


def _classify_network_error(exc: NetworkError) -> AcoustIdError:
    """把 ``NetworkError`` 归成 AcoustID 的四种可读错误之一。

    为什么要归：``HttpClient`` 把 429 与 5xx 一起重试，重试耗尽后统一抛
    ``NetworkError("请求失败：...")``，状态码只留在文本里。用户看到
    「请求失败」并不知道该等一会儿还是该换 key，所以这里按状态码再分一层。

    取状态码的顺序是「异常自身的 code 属性 → 异常链里的 HTTPError → 文本」：
    前两者是结构化的、不会误判；文本匹配是兜底，只在别的路都拿不到时生效。
    """
    code = getattr(exc, "code", None)
    if code is None:
        cause = getattr(exc, "__cause__", None) or getattr(exc, "__context__", None)
        code = getattr(cause, "code", None)
    text = str(exc)
    if code == 429 or "429" in text:
        return AcoustIdError(ACOUSTID_RATE_LIMITED)
    return AcoustIdError(ACOUSTID_NETWORK)


def _first_recording_names(recordings: Any) -> Optional[AcoustIdMatch]:
    """从 ``results[i].recordings`` 里取第一条有效录音的 (id, title, artist)。

    返回 ``None`` 表示这一条结果不可用，调用方跳过它继续处理下一条。

    为什么只取第一条：AcoustID 的 ``recordings`` 按它自己的相关度排好序，
    第一条就是它认为最佳的那个；把整串都摊平成多个候选只会让上层多一轮
    无意义的比较，而 AcoustID 的分数已经表达过倾向了。
    """
    if not isinstance(recordings, list) or not recordings:
        return None
    for recording in recordings:
        if not isinstance(recording, dict):
            continue
        recording_id = recording.get("id")
        if not isinstance(recording_id, str) or not recording_id:
            # 没有 recording id 的结果无法继续查 MusicBrainz，等于无用
            continue
        title = recording.get("title")
        return AcoustIdMatch(
            recording_id=recording_id,
            score=0.0,  # 分数由调用方从外层 results 项填入
            title=title if isinstance(title, str) else "",
            artist=_join_artists(recording.get("artists")),
        )
    return None


def _join_artists(artists: Any) -> str:
    """把 AcoustID 的 ``artists`` 数组拼成一行人名串。

    ``joinphrase`` 要跟着走：日文/中文条目里常见 ``первый`` + ``feat.`` 这类
    连接词，丢掉它会拼出「A B」而不是「A feat. B」，与标签里已有的写法对不上，
    后续相似度比较会白白扣分。
    """
    if not isinstance(artists, list):
        return ""
    parts: list[str] = []
    for entry in artists:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        parts.append(name.strip() + str(entry.get("joinphrase") or ""))
    return "".join(parts).strip()


def _parse_results(payload: Any) -> list[AcoustIdMatch]:
    """解析 ``results`` 数组，跳过结构坏掉的条目。

    三种坏法在 AcoustID 的真实返回里都见过：``recordings`` 缺失、``score``
    给了字符串、``recording.id`` 缺失。只要有一条坏掉就整批失败，会让一次
    结果里 90% 的好数据跟着丢 —— 所以逐条跳过。
    """
    if not isinstance(payload, dict):
        return []
    results = payload.get("results")
    if not isinstance(results, list):
        return []
    matches: list[AcoustIdMatch] = []
    for entry in results:
        if not isinstance(entry, dict):
            continue
        raw_score = entry.get("score")
        # bool 是 int 的子类，`isinstance(True, (int, float))` 为真；
        # 把它当分数会得到一个荒诞的 1.0 分，必须单独排除。
        if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)):
            continue
        match = _first_recording_names(entry.get("recordings"))
        if match is None:
            continue
        match.score = float(raw_score)
        matches.append(match)
    # 降序：上层要用「最像的那个」，让它先看到高分项，不必自己再排一遍
    matches.sort(key=lambda item: item.score, reverse=True)
    return matches


def lookup(
    client: HttpClient,
    fp: Fingerprint,
    api_key: str,
    *,
    meta: str = "recordings",
) -> list[AcoustIdMatch]:
    """查 AcoustID，返回按 ``score`` 降序的匹配；识别不出来返回空列表。

    状态码分支必须分开处理，这是本模块最容易做错的地方：

    * HTTP 429 → ``ACOUSTID_RATE_LIMITED``（等一会儿再来）
    * ``status == "error"`` 且 message 含 ``invalid API key`` → ``ACOUSTID_KEY_INVALID``
    * ``status == "error"`` 但非 key 问题 → ``ACOUSTID_SERVICE_ERROR``
      （服务连上了却回了异常，动作是稍后重试，不是检查网络）
    * ``status == "ok"`` 但 ``results`` 为空 → **返回空列表，不抛**
      「没识别出来」是正常结果，不是错误。抛异常会让界面在批量处理几百首
      冷门曲目时弹满红框，而其中绝大多数只是库里没有。
    * 网络异常/超时 → ``ACOUSTID_NETWORK``
    * ``api_key`` 为空 → ``ACOUSTID_NO_KEY``（本地就能判，不必先发一次注定失败的请求）
    """
    key = (api_key or "").strip()
    if not key:
        raise AcoustIdError(ACOUSTID_NO_KEY)
    if not fp.fingerprint:
        # 空指纹不该发出去：AcoustID 会回 400，而归因会指向「参数错误」，
        # 掩盖真正的原因（上游没算出指纹）。
        return []
    params = {
        "client": key,
        "duration": str(int(round(fp.duration))),
        "fingerprint": fp.fingerprint,
        "meta": meta,
        "format": "json",
    }
    try:
        payload = client.get_json(
            ACOUSTID_ENDPOINT,
            params=params,
            min_interval=MIN_INTERVAL,
            attempts=2,
        )
    except NetworkError as exc:
        log.info("AcoustID 查询失败：%s", exc)
        raise _classify_network_error(exc) from exc

    if not isinstance(payload, dict):
        # HTTP 200 但响应体不是 JSON 对象：反代回了 HTML 错误页、或接口结构变更。
        # 连接是成功的，报「无法连接」同样是误导 —— 用户会去查网络和 DNS。
        raise AcoustIdError(ACOUSTID_SERVICE_ERROR)
    status = payload.get("status")
    if status == "error":
        raise AcoustIdError(_error_message(payload.get("error")))
    return _parse_results(payload)


def _error_message(error: Any) -> str:
    """把 AcoustID 的 ``error`` 对象映射成可读的中文文案。

    只把「key 无效」单独识别出来：那是用户唯一能自己动手修的一类。其余错误码
    落到 ``ACOUSTID_SERVICE_ERROR``（服务连上了但回了异常，动作是稍后重试），
    **不**能用「无法连接」——那会把用户引去查网络和 DNS，方向就错了。

    真实错误码仍然写进日志：文案给用户，码给排查，两者都要。
    """
    message = ""
    if isinstance(error, dict):
        message = str(error.get("message") or "")
    elif isinstance(error, str):
        message = error
    lowered = message.lower()
    if "invalid api key" in lowered or "invalid client" in lowered:
        # AcoustID 对「没传 key」和「key 不对」都回这句；前者在本地已被拦下，
        # 所以走到这里必然是 key 本身有问题。
        return ACOUSTID_KEY_INVALID
    log.info("AcoustID 返回错误：%s", message or error)
    return ACOUSTID_SERVICE_ERROR
