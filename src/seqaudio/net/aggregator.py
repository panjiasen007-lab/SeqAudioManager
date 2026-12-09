"""多源聚合与自动切换（需求 3.2.4 / 3.2.7）。

元数据 / 歌词 / 封面都走这里统一调度，而不是散落在 Matcher 里：

* **顺序即优先级**：默认 元数据 MusicBrainz → iTunes → 网易云；
  歌词 LRCLIB → 网易云；封面 Cover Art Archive → iTunes/网易云。
* **自动切换**：某一源失败（网络错误或返回空）就静默换下一个，
  任何一个成功即返回；全失败返回空。任何单源故障都不会拖慢整批任务。
* 每个源内部已有自己的限流与熔断，这里只负责"接力"，不重复造轮子。

网易云为社区逆向的公开接口，仅作兜底；歌词版权归原权利人，软件不存储不分发。
"""

from __future__ import annotations

import logging
from typing import Callable, Iterable, Optional

from ..core.model import MatchCandidate
from ..core.text import artist_match, similarity_strict
from . import artist as artist_mod
from . import coverart, itunes, lrclib, musicbrainz, netmusic, qqmusic
from .http import HttpClient, sniff_image_mime

log = logging.getLogger(__name__)

# ---- 源键与默认顺序 ----
# 源键是**稳定的机器标识**（存进配置文件、在顺序表里移动），与展示名分开：
# 展示名要翻译、会随文案调整，用它当键会在改一次文案后让所有用户的顺序失效。
SOURCE_NETMUSIC = "netmusic"
SOURCE_QQMUSIC = "qqmusic"
SOURCE_MUSICBRAINZ = "musicbrainz"
SOURCE_ITUNES = "itunes"
SOURCE_LRCLIB = "lrclib"
SOURCE_COVERART = "coverart"
#: 封面专用：用匹配候选自带的 cover_url（国内搜索结果里通常是原版专辑图）
SOURCE_CANDIDATE = "candidate"

#: 默认顺序必须与顺序化改造**之前**的硬编码顺序逐项一致。
#:
#: 这是硬约束：大量用户依赖「中文歌优先国内源」这个行为（见 search_metadata
#: 的注释），顺序化只能让默认路径走同样的逻辑，不能顺手"优化"。
DEFAULT_METADATA_ORDER: tuple[str, ...] = (
    SOURCE_NETMUSIC, SOURCE_QQMUSIC, SOURCE_MUSICBRAINZ, SOURCE_ITUNES,
)
DEFAULT_LYRICS_ORDER: tuple[str, ...] = (
    SOURCE_NETMUSIC, SOURCE_QQMUSIC, SOURCE_LRCLIB,
)
DEFAULT_COVER_ORDER: tuple[str, ...] = (
    SOURCE_CANDIDATE, SOURCE_COVERART, SOURCE_ITUNES,
)

#: 元数据源的展示名（日志与调试用；界面文案由 UI 层的 i18n 提供）。
_METADATA_LABELS = {
    SOURCE_NETMUSIC: "网易云",
    SOURCE_QQMUSIC: "QQ音乐",
    SOURCE_MUSICBRAINZ: "MusicBrainz",
    SOURCE_ITUNES: "iTunes",
}


def merge_order(keys: Iterable[str], default: tuple[str, ...]) -> tuple[str, ...]:
    """把任意来源的键序列规整成「给定顺序 + 补全剩余默认源」。

    这是 ``parse_order`` 的元组版本，供三个数据源函数在**运行时**归一化
    调用方传进来的 ``order``：调用方可能只写了前两个源，剩下的必须补齐到末尾，
    否则「只调顺序」就等于「静默关掉了其余源」。

    与 ``parse_order`` 共享同一套规则（未知丢弃、去重、补全），只是输入形态
    不同 —— 两条路径各写一遍规则迟早会不一致。
    """
    seen: set[str] = set()
    result: list[str] = []
    for piece in keys or ():
        key = str(piece).strip().lower()
        if not key or key in seen or key not in default:
            continue
        seen.add(key)
        result.append(key)
    for key in default:
        if key not in seen:
            result.append(key)
    return tuple(result)


def parse_order(raw: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """把逗号分隔的顺序串解析成源键元组。

    * 空串/纯空白 → 返回 ``default``（旧配置没有这个字段时的正常路径）
    * 未知键丢弃：源被重命名或删除后，旧配置里的键不该让整个匹配流程炸掉
    * 重复键只留第一次出现：顺序表里同一个源写两遍会让「上移」行为变得诡异
    * **不在 ``raw`` 里但属于 ``default`` 的源追加到末尾** —— 这是关键决策。
      用户只调了前两个源、配置里就只存这两个时，剩下的源不该凭空消失：
      否则「我只想调顺序」会变成「我顺手关掉了三个源」，是最坏的意外后果。
      真正的禁用由 ``*_sources_disabled`` 表达，不该由顺序串兼职。

    也正因最后这条，新版本新增一个源时，老用户的配置会自动把它放在末尾 ——
    不会因为「配置里没写」而永久看不到新源。
    """
    if not raw or not raw.strip():
        return tuple(default)
    return merge_order(raw.split(","), default)


def _first_nonempty(
    providers: list[tuple[str, Callable[[], list[MatchCandidate]]]],
    accept: Optional[Callable[[MatchCandidate], bool]] = None,
    keep_as_fallback: Optional[Callable[[MatchCandidate], bool]] = None,
    sort_key: Optional[Callable[[MatchCandidate], float]] = None,
) -> list[MatchCandidate]:
    """按顺序尝试，返回第一个「有结果且能通过校验」的源。

    ``accept`` 用来挡掉明显搜错的源：数据源对冷门/中文曲目的召回质量参差，
    经常把完全无关的热门歌排在第一（搜「终有一天感动你」返回
    「Right Here Waiting」）。不加校验就返回，等于把错的结果当成命中。

    ``keep_as_fallback`` 决定「全源都不合格」时留什么当备胎：只保留歌名至少
    对得上的那几条，不能整批原样带回 —— 那样等于校验白做。
    """
    fallback: list[MatchCandidate] = []
    for name, fetch in providers:
        try:
            candidates = fetch()
        except Exception as exc:  # noqa: BLE001 - 单个源抛错不影响后续源
            log.debug("数据源 %s 异常：%s", name, exc)
            continue
        if not candidates:
            continue
        if accept is None:
            log.debug("元数据命中 %s（%d 条）", name, len(candidates))
            return candidates
        kept = [c for c in candidates if accept(c)]
        if kept:
            log.debug("元数据命中 %s（%d/%d 条通过校验）", name, len(kept), len(candidates))
            if sort_key is not None:
                # 数据源自带的排名只反映「搜索相关度」，不区分录音室版与 Live、
                # 也不认识译名。按内容吻合度重排，让最像的那条排第一 ——
                # 界面上默认选中的就是第一条，排错等于匹配错。
                kept.sort(key=sort_key, reverse=True)
            return kept
        log.debug("数据源 %s 的 %d 条候选都与查询不符，换下一个", name, len(candidates))
        if not fallback and keep_as_fallback is not None:
            similar = [c for c in candidates if keep_as_fallback(c)]
            if similar:
                fallback = similar
    return fallback


def search_metadata(
    client: HttpClient,
    title: str,
    artist: str = "",
    album: str = "",
    *,
    duration: Optional[float] = None,
    use_mb: bool = True,
    use_itunes: bool = True,
    use_netmusic: bool = True,
    use_qqmusic: bool = True,
    order: Optional[tuple[str, ...]] = None,
) -> list[MatchCandidate]:
    """按优先级多源检索，默认 **网易云 → QQ 音乐 → MusicBrainz → iTunes**。

    ``order`` 让用户可在设置里调换顺序；不传时走 ``DEFAULT_METADATA_ORDER``，
    与顺序化改造之前逐项一致（大量用户依赖「中文歌优先国内源」这个行为）。

    为什么国内源排前面：中文曲库里它们的覆盖率最高，专辑名、曲序、封面都是
    中文原版信息；MusicBrainz 对华语流行的收录经常只有英文拼写或干脆没有，
    iTunes 的专辑名则常被本地化成「xxx - Single」。以前把 MB 排第一，结果是
    中文专辑大量落到 iTunes 的英文条目上，封面和曲序都跟着偏。

    每个源的结果先过一遍「像不像这首歌」的校验（标题相似度或时长接近），
    全都不像就换下一个源；四个源都不像时退回第一个源的结果当备胎，
    免得冷门曲目直接变成「未匹配」。

    MB / iTunes 仍然保留在末尾兜底：冷门与海外曲目只有它们有。
    """

    def accept(cand: MatchCandidate) -> bool:
        # 三道关，按可信度从高到低 ——
        # 1) 标题像 + 歌手像：最可靠；
        # 2) 标题像但歌手不同：只在时长吻合时放行（合唱/翻唱常写成不同艺名）；
        # 3) 标题不像：只在时长几乎一致时放行（改过名的版本）。
        # 用 strict 版本：评分那边允许「同长度中文」的宽容兜底，但选源不能 ——
        # 否则「旧朋友」会把「给朋友」当成命中，正确的源反而轮不到。
        """判断某个源的候选是否「够像这首歌」——三道关按可信度从高到低。

        1) 标题像 + 歌手像：最可靠，直接收；
        2) 标题像但歌手不同：只在时长吻合（±3 秒）时放行 —— 合唱/翻唱常写成
           不同艺名，但有时间对得上作保；
        3) 标题不像：只在时长几乎一致时放行 —— 改过名的版本靠时长救回。

        用 ``similarity_strict`` 而不是评分那边的宽容版：评分允许「同长度中文」
        的兜底，但**选源**不能 —— 否则「旧朋友」会把「给朋友」当成命中，
        正确的源反而轮不到，整批匹配会稳定地错到另一个源上。
        """
        duration_ok = bool(
            duration and cand.duration and abs(cand.duration - duration) <= 3.0
        )
        artist_ok = artist_match(artist, cand.artist) >= 0.5 if artist else True
        title_ok = similarity_strict(title, cand.title) >= 0.75
        if not title_ok:
            # 歌名完全对不上时，时长一致**不足以**放行 —— 见过搜「给你们」
            # 返回「时间请回答」，两首歌时长恰好都是 285 秒。必须歌手也对得上。
            return duration_ok and artist_ok
        if artist_ok:
            return True
        # 歌名对、歌手不同：只在时长吻合时放行（合唱/翻唱常写成不同艺名）
        return duration_ok

    # ``use_*`` 是「这一档能不能用」的总闸，``order`` 只管「能用的话先试谁」。
    # 两者正交：禁用某个源靠 use_*（或配置里的 *_sources_disabled，由调用方先
    # 从顺序里剔掉），而不是把顺序当禁用名单用。
    fetchers: dict[str, Callable[[], list[MatchCandidate]]] = {}
    if use_netmusic:
        fetchers[SOURCE_NETMUSIC] = lambda: netmusic.search(client, title, artist)
    if use_qqmusic:
        fetchers[SOURCE_QQMUSIC] = lambda: qqmusic.search(client, title, artist)
    if use_mb:
        fetchers[SOURCE_MUSICBRAINZ] = (
            lambda: musicbrainz.search_recordings(client, title, artist, album))
    if use_itunes:
        fetchers[SOURCE_ITUNES] = lambda: itunes.search(client, title, artist)
    providers: list[tuple[str, Callable[[], list[MatchCandidate]]]] = [
        (_METADATA_LABELS[key], fetchers[key])
        for key in merge_order(order or (), DEFAULT_METADATA_ORDER)
        if key in fetchers
    ]

    def keep_as_fallback(cand: MatchCandidate) -> bool:
        # 备胎只留「歌名至少对得上」的：整批原样带回会把《偷心》《吻别》
        # 这种搜错的热门歌也一起塞给评分层，等于没校验。
        """判断某个候选能否进「备胎池」（歌名至少对得上）。

        整批原样带回会把《偷心》《吻别》这种搜错的热门歌一起塞给评分层，
        等于没校验 —— 备胎池存在的意义是「当前源都不像时还能试试别的」，
        而不是「什么都留着」。
        """
        return similarity_strict(title, cand.title) >= 0.5

    def rank(cand: MatchCandidate) -> float:
        """内容吻合度：歌名 55% + 歌手 25% + 时长 20%。"""
        title_sim = similarity_strict(title, cand.title)
        artist_sim = artist_match(artist, cand.artist) if artist else 1.0
        if duration and cand.duration:
            dur_sim = max(0.0, 1.0 - abs(cand.duration - duration) / 30.0)
        else:
            dur_sim = 0.5  # 未知给中性分，不奖不罚
        return title_sim * 0.55 + artist_sim * 0.25 + dur_sim * 0.20

    candidates = _first_nonempty(providers, accept, keep_as_fallback, rank)
    if candidates:
        return candidates
    # 全空时放宽：歌手可能写错，只按标题再试一次。
    # 这里也要跟着 ``order`` 走 —— 否则用户把 iTunes 排第一、带歌手搜不到时，
    # 放宽这一轮会突然从国内源开始，与他在设置里看到、刚确认过的顺序矛盾。
    relaxed: dict[str, Callable[[], list[MatchCandidate]]] = {}
    if use_netmusic:
        relaxed[SOURCE_NETMUSIC] = lambda: netmusic.search(client, title, "")
    if use_qqmusic:
        relaxed[SOURCE_QQMUSIC] = lambda: qqmusic.search(client, title, "")
    if use_mb:
        relaxed[SOURCE_MUSICBRAINZ] = (
            lambda: musicbrainz.search_recordings(client, title, "", album))
    if use_itunes:
        relaxed[SOURCE_ITUNES] = lambda: itunes.search(client, title, "")
    for key in merge_order(order or (), DEFAULT_METADATA_ORDER):
        fetch = relaxed.get(key)
        if fetch is None:
            continue
        candidates = fetch()
        if candidates:
            return candidates
    return []


def fetch_lyrics(
    client: HttpClient,
    title: str,
    artist: str = "",
    album: str = "",
    duration: Optional[float] = None,
    *,
    use_lrclib: bool = True,
    use_netmusic: bool = True,
    use_qqmusic: bool = True,
    _retry_without_artist: bool = True,
    order: Optional[tuple[str, ...]] = None,
) -> Optional[lrclib.LyricsResult]:
    """歌词：默认 **网易云 → QQ 音乐 → LRCLIB**（``order`` 可调换）。

    国内源排前面是因为中文歌的歌词在它们那里最全，且带逐行时间轴；LRCLIB 是
    社区库，华语老歌经常没有条目。``duration`` 会传给国内源，让它们按时长挑
    候选（避免贴上同名 LIVE / 翻唱 / 伴奏版的歌词）。

    带歌手搜完一轮仍为空、且歌手名可疑时，会**只按歌名再试一次**：曲库里的
    歌手字段常是拼音（``Deng1xiajiuhuijia``）、群星合集（``新时代明星团``）或
    干脆写错，带着这种歌手去搜反而把正确的条目挡住。
    """
    fetchers: dict[str, Callable[[], Optional[lrclib.LyricsResult]]] = {}
    if use_netmusic:
        fetchers[SOURCE_NETMUSIC] = lambda: netmusic.lyrics(
            client, title, artist, duration=duration or 0.0)
    if use_qqmusic:
        fetchers[SOURCE_QQMUSIC] = lambda: qqmusic.lyrics(
            client, title, artist, duration=duration or 0.0)
    if use_lrclib:
        fetchers[SOURCE_LRCLIB] = lambda: lrclib.fetch_lyrics(
            client, title, artist, album, duration)
    for key in merge_order(order or (), DEFAULT_LYRICS_ORDER):
        fetch = fetchers.get(key)
        if fetch is None:
            continue
        try:
            result = fetch()
        except Exception as exc:  # noqa: BLE001 - 单源异常不得中断接力
            log.debug("歌词源 %s 异常：%s", key, exc)
            continue
        if result:
            return result
    if artist and _retry_without_artist:
        # ``order`` 必须一并透传：漏掉它会让「第一次带歌手搜不到、第二次裸歌名
        # 重试」这一轮悄悄退回默认顺序 —— 用户刚调好的优先级到第二轮就失效，
        # 而那一轮往往才是真正出结果的那次。
        return fetch_lyrics(
            client, title, "", album, duration,
            use_lrclib=use_lrclib,
            use_netmusic=use_netmusic,
            use_qqmusic=use_qqmusic,
            _retry_without_artist=False,
            order=order,
        )
    return None


def fetch_cover(
    client: HttpClient,
    candidate: MatchCandidate,
    *,
    use_coverart: bool = True,
    use_remote: bool = True,
    order: Optional[tuple[str, ...]] = None,
) -> tuple[Optional[bytes], str]:
    """按候选已有信息抓封面。

    默认顺序 ``candidate → coverart → itunes``（``order`` 可调换）。

    顺序随来源走：**国内源（网易云 / QQ）优先用候选自带的 cover_url** ——
    那是原版专辑图，尺寸和清晰度都比 CAA 的扫描件稳定；其它来源（MusicBrainz
    等）先试 CAA（release_id 精确对应那张发行版），再退回 cover_url。
    """
    def from_candidate() -> tuple[Optional[bytes], str]:
        """国内源候选自带的 cover_url（原版专辑图，比 CAA 扫描件稳定）。

        非国内源直接跳过这一步：它们的候选即使带 cover_url 也是搜索结果的
        缩略图，质量不如 CAA 的对应发行版扫描件 —— 这正是原实现里那个
        ``domestic`` 判断存在的理由。
        """
        if not use_remote:
            return None, ""
        domestic = candidate.source in ("网易云", "QQ音乐")
        if not domestic:
            return None, ""
        url = candidate.cover_url
        if not url and candidate.source == "网易云":
            url = netmusic.song_cover_url(client, candidate)
        if not url:
            return None, ""
        return itunes.cover(client, url)

    def from_coverart() -> tuple[Optional[bytes], str]:
        """CAA：``release_id`` 精确对应那张发行版，只有它有才试。"""
        if not use_coverart or not candidate.release_id:
            return None, ""
        return coverart.cover_for_release(client, candidate.release_id)

    def from_itunes() -> tuple[Optional[bytes], str]:
        """兜底：候选自带的任意 cover_url（来源不限）。"""
        if not use_remote or not candidate.cover_url:
            return None, ""
        return itunes.cover(client, candidate.cover_url)

    steps = {
        SOURCE_CANDIDATE: from_candidate,
        SOURCE_COVERART: from_coverart,
        SOURCE_ITUNES: from_itunes,
    }
    for key in merge_order(order or (), DEFAULT_COVER_ORDER):
        fetch = steps.get(key)
        if fetch is None:
            continue
        try:
            data, mime = fetch()
        except Exception as exc:  # noqa: BLE001 - 单源异常不得中断接力
            log.debug("封面源 %s 异常：%s", key, exc)
            continue
        if data:
            return data, mime
    return None, ""


def _download_remote(client: HttpClient, url: str) -> tuple[Optional[bytes], str]:
    """下载远程封面字节并嗅探 MIME（失败返回 ``(None, "")``）。

    ``attempts=1`` 且 ``timeout=6.0``：封面是「有则加分、没有也能用」的
    装饰项，重试与长超时会拖慢整批处理，性价比极低。

    ``len(data) <= 128`` 视为无效：部分 CDN 对不存在的图返回一个极短的
    错误页（HTTP 200），不去掉这个坑会让封面列出现一堆「有封面」的空图。

    MIME 靠字节嗅探而不是信任响应头：这些第三方接口的 ``Content-Type``
    经常是错的或者干脆是 ``application/octet-stream``。
    """
    if not url:
        return None, ""
    try:
        data = client.get_bytes(url, max_size=5 * 1024 * 1024, attempts=1, timeout=6.0)
    except Exception:  # noqa: BLE001
        return None, ""
    if not data or len(data) <= 128:
        return None, ""
    return data, sniff_image_mime(data)


def _cover_from_search(
    search_fn: Callable[..., list[MatchCandidate]],
    client: HttpClient,
    query: str,
    artist: str,
    resolve=None,
) -> tuple[Optional[bytes], str]:
    """用某个源的搜索结果里第一条带图的候选下载封面。

    ``resolve`` 用于「候选没带图片地址」的来源（网易云搜索接口只给 picId），
    传进来一个 ``(client, candidate) -> url`` 的回调去补一次详情。
    """
    try:
        candidates = search_fn(client, query, artist)
    except Exception as exc:  # noqa: BLE001 - 单个源失败不影响后续
        log.debug("封面检索失败（%s）：%s", query, exc)
        return None, ""
    for cand in candidates[:3]:  # 前三条够了，避免逐条补详情拖慢
        url = cand.cover_url
        if not url and resolve is not None:
            try:
                url = resolve(client, cand)
            except Exception as exc:  # noqa: BLE001
                log.debug("补封面地址失败：%s", exc)
                url = ""
        if not url:
            continue
        img, mime = _download_remote(client, url)
        if img:
            return img, mime
    return None, ""


def fetch_album_cover(
    client: HttpClient,
    title: str,
    artist: str = "",
    album: str = "",
    *,
    use_itunes: bool = True,
    use_netmusic: bool = True,
    use_qqmusic: bool = True,
) -> tuple[Optional[bytes], str, str]:
    """按「专辑 + 歌手」搜一张封面，返回 (字节, mime, 来源)。

    这是「每文件夹一张 cover」的二级兜底：曲目本身没匹配到封面时，
    用专辑名再搜一次。用专辑名优先（比歌名更稳），搜不到再退回歌名。

    顺序：**网易云 → QQ 音乐 → iTunes**。中文专辑在两家国内源的图是原版封面且
    尺寸稳定；iTunes 对华语老碟常常只有低分辨率或干脆没有条目。
    """
    query_title = (album or title).strip()
    if not query_title:
        return None, "", ""

    providers: list[tuple[str, bool, Callable[..., list[MatchCandidate]], object]] = [
        # 网易云的搜索接口只返回 picId，要额外查一次详情才能拿到图片地址
        ("网易云", use_netmusic, netmusic.search, netmusic.song_cover_url),
        ("QQ音乐", use_qqmusic, qqmusic.search, None),
        ("iTunes", use_itunes, itunes.search, None),
    ]
    for name, enabled, search_fn, resolve in providers:
        if not enabled:
            continue
        img, mime = _cover_from_search(search_fn, client, query_title, artist, resolve)
        if img:
            return img, mime, name
        # 专辑名搜不到再按歌名搜一次
        if album and album != title:
            img, mime = _cover_from_search(search_fn, client, title, artist, resolve)
            if img:
                return img, mime, name

    return None, "", ""


def fetch_artist_photo(
    client: HttpClient,
    artist: str = "",
    *,
    use_deezer: bool = True,
    use_netmusic: bool = True,
) -> tuple[Optional[bytes], str, str]:
    """歌手照片兜底：Deezer → 网易云。返回 (字节, mime, 来源)。"""
    return artist_mod.fetch_artist_photo(
        client, artist, use_deezer=use_deezer, use_netmusic=use_netmusic
    )
