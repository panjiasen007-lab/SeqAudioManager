"""MusicBrainz 数据源适配（主元数据源，需求 3.2.1）。

公开 API：``https://musicbrainz.org/ws/2``
使用条款要求：必须带可识别的 User-Agent、单 IP 平均 1 req/s 限流、结果缓存。
这里通过 ``HostRateLimiter`` + ``DiskCache`` 双重保障，避免被封。
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

from ..core.model import MatchCandidate
from .http import HttpClient, NetworkError

log = logging.getLogger(__name__)

BASE = "https://musicbrainz.org/ws/2"
#: MusicBrainz 硬性要求：1 次/秒
MIN_INTERVAL = 1.1

_LUCENE_SPECIAL = re.compile(r'([+\-&|!(){}\[\]^"~*?:\\/])')

#: MusicBrainz 用这些占位串表示"未知专辑"，写进标签只会污染曲库
_PLACEHOLDER_ALBUMS = {
    "", "[unknown]", "[no album]", "[none]", "(unknown)", "unknown",
    "[unknown album]", "[no title]",
}

#: 现场版 / 精选集 / 合集的特征词（转小写匹配）
_COMPILATION_HINTS = (
    "live", "concert", "in concert", "unplugged",
    "演唱会", "演唱會", "音乐会", "音樂會", "演奏会",
    "精选", "精選", "合集", "合辑", "合輯", "珍藏", "纪念", "紀念",
    "compilation", "greatest hits", "best of", "collection", "anthology",
    "remix", "karaoke", "伴奏",
    "bootleg", "盗版", "私制", "私製", "刻录", "刻錄",
)


def _is_placeholder_album(value: str) -> bool:
    """识别 MusicBrainz 的伪专辑名。

    社区条目里存在大量 ``[unknown]``、``[unknown Jay Chou 永恒金曲 bootleg release]``
    这类占位名 —— 它们是数据维护者给「未知出处」打的标记，不是真实专辑。
    写进标签只会污染曲库，还会让重命名生成 ``[unknown ...]`` 这种目录。
    """
    text = (value or "").strip()
    if not text:
        return True
    low = text.lower()
    if low in _PLACEHOLDER_ALBUMS:
        return True
    if low.startswith("[unknown") or low.startswith("unknown ") or low.startswith("(unknown"):
        return True
    # 纯方括号包裹且内容不是正式专辑名的（如 "[bootleg]"、"[single]"）
    if text.startswith("[") and text.endswith("]"):
        return True
    return False


def _looks_compilation(*texts: str) -> bool:
    """按关键词猜这是不是精选集/合辑（用于给发行版降权）。

    拼起来一次性判断而不是逐个文本判断：关键词可能分散在标题与发行版名里
    （``某某乐队 精选`` + ``Best of ...``），分开判会漏掉组合证据。
    """
    joined = " ".join(t.lower() for t in texts if t)
    return any(hint in joined for hint in _COMPILATION_HINTS)


def _escape(value: str) -> str:
    """转义 Lucene 查询里的特殊字符，并去掉双引号。

    双引号直接删而不是转义：这些查询字段本身就用 ``"..."`` 包成 phrase，
    值里再出现一个引号会把 phrase 提前截断，整个查询语法崩溃（表现为接口
    返回 400 而不是空结果，更难排查）。

    用 ``sub(r"\\\1", ...)`` 反斜杠转义而不是加引号：MusicBrainz 的 search
    接口基于 Lucene，反斜杠是它的标准转义方式。
    """
    return _LUCENE_SPECIAL.sub(r"\\\1", value.replace('"', ""))


def _has_cjk(text: str) -> bool:
    """判断字符串是否含中日韩统一表意文字。

    用码点区间而不是 ``isalpha()``：后者对中文也返回 ``True``，无法区分
    「需要去掉 artist 限定重查」的中文名与英文名（英文名精确匹配通常有效）。
    """
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def build_query(title: str, artist: str = "", album: str = "") -> str:
    """拼 MusicBrainz 的 recording 检索式：标题 + 歌手 + 专辑，AND 连接。

    三个字段都包成 phrase（``recording:"..."``）：不带引号的裸词会被分词，
    ``The Wall`` 会被拆成 ``The`` 与 ``Wall`` 两个词分别匹配，返回一堆无关结果。

    末尾的 ``or`` 分支在理论上是死代码（title 为空时调用方已提前返回），
    但保留它让函数对任何输入都产出合法查询串，不必依赖调用方的提前检查。
    """
    parts = []
    if title:
        parts.append(f'recording:"{_escape(title)}"')
    if artist:
        parts.append(f'artist:"{_escape(artist)}"')
    if album:
        parts.append(f'release:"{_escape(album)}"')
    return " AND ".join(parts) or f'recording:"{_escape(title)}"'


def search_recordings(
    client: HttpClient,
    title: str,
    artist: str = "",
    album: str = "",
    *,
    limit: int = 6,
) -> list[MatchCandidate]:
    """按标题/歌手检索录音，返回候选列表（已按源分数降序）。

    中文歌手名（简体）与 MusicBrainz 繁体库不匹配（周杰伦 vs 周杰倫），
    精确 phrase 的 ``artist:"..."`` 会把结果直接清空。命中为空时自动去掉
    artist 限定重查一次，繁简归一交给 matcher 的 ``similarity`` 处理。
    """
    if not title.strip():
        return []

    def _run(query: str) -> list[MatchCandidate]:
        """发一次检索请求并把结果转成候选列表（已按源分数降序）。

        网络异常与解析异常分开捕获：``NetworkError`` 是预期内的（超时/限流），
        记 info 级；其余异常记 warning —— 后者往往意味着接口返回体结构变了，
        需要在日志里被看见，但不该把整批匹配打断。
        """
        params = {"query": query, "fmt": "json", "limit": str(limit)}
        try:
            payload = client.get_json(f"{BASE}/recording", params=params, min_interval=MIN_INTERVAL)
        except NetworkError as exc:
            log.info("MusicBrainz 检索失败：%s", exc)
            return []
        except Exception as exc:  # noqa: BLE001
            log.warning("MusicBrainz 异常：%s", exc)
            return []

        recordings = (payload or {}).get("recordings") or []
        candidates: list[MatchCandidate] = []
        for item in recordings:
            candidate = _to_candidate(item)
            if candidate:
                candidates.append(candidate)
        candidates.sort(key=lambda c: c.raw_score, reverse=True)
        return candidates

    candidates = _run(build_query(title, artist, album))
    if not candidates and artist and _has_cjk(artist):
        log.debug("MusicBrainz 中文歌手名精确匹配为空，去掉 artist 限定重查")
        candidates = _run(build_query(title, "", album))
    return candidates


def _artist_name(item: dict[str, Any]) -> str:
    """把 ``artist-credit`` 数组拼成完整艺术家串。

    ``joinphrase`` 必须保留：``A feat. B``、``A & B``、``A vs. B`` 的区别
    全在这个连接词里，丢了之后所有合作曲目都变成 ``AB`` 这样的连写。

    兼容 ``credit`` 是纯字符串的情况：MusicBrainz 在部分接口版本里直接返回
    名字字符串，只处理 dict 会抛 AttributeError 把整批检索弄断。
    """
    credits = item.get("artist-credit") or []
    names: list[str] = []
    for credit in credits:
        if isinstance(credit, str):
            names.append(credit)
            continue
        name = credit.get("name") or (credit.get("artist") or {}).get("name") or ""
        if name:
            names.append(name + (credit.get("joinphrase") or ""))
    return "".join(names).strip()


def _pick_release(item: dict[str, Any]) -> Optional[dict[str, Any]]:
    """从候选发行版里挑最可能是「原始录音室专辑」的那一个。

    MusicBrainz 的 search 接口会把演唱会、精选集、纪念合集一起返回，
    而且顺序往往把现场版排前面。若不做筛选，同一张录音室专辑会被写成
    「某某演唱会」+ 现场年份，整批曲目的专辑信息就散了。
    """
    releases = [r for r in (item.get("releases") or []) if r]
    if not releases:
        return None

    import datetime

    current_year = datetime.date.today().year

    def score(release: dict[str, Any]) -> tuple[int, int]:
        """给候选发行版打权重分，返回 ``(权重, -年份)`` 供 ``max`` 取优。

        加权的每一项都对应一类真实的错配：有曲目表 +3（说明是正式发行而不是
        只挂了名字的空壳），有日期 +2，类型是 album/ep +3；而 compilation/live/
        remix/soundtrack 各 -4、``secondary-types`` 命中同类再 -3、标题像合辑 -5、
        专辑名是占位符 -6。把这些信号叠起来，现场版与精选集才会被稳定压到后面。

        第二项返回 ``-year`` 而不是 ``year``：``max`` 取最大，想让年份**更早**的
        优先就得取负。无年份时给 ``-9999`` 让它排在最后（没日期的条目通常信息不全）。
        """
        weight = 0
        title = (release.get("title") or "")
        media = release.get("media") or []
        has_tracks = any(m.get("track") for m in media)
        rg = release.get("release-group") or {}
        primary = (rg.get("primary-type") or "").lower()
        secondaries = [s.lower() for s in (rg.get("secondary-types") or [])]
        date = (release.get("date") or "").strip()

        if has_tracks:
            weight += 3
        if date:
            weight += 2
        if primary in ("album", "ep"):
            weight += 3
        if primary in ("compilation", "live", "remix", "soundtrack", "dj-mix", "mixtape"):
            weight -= 4
        if any(s in ("live", "compilation", "remix", "dj-mix", "mixtape", "bootleg")
               for s in secondaries):
            weight -= 3
        if _looks_compilation(title):
            weight -= 5
        if _is_placeholder_album(title):
            weight -= 6

        # 未来日期基本是错误数据（社区条目被误填），降权
        year = 0
        try:
            year = int(date[:4])
            if year > current_year:
                weight -= 4
        except ValueError:
            pass

        # 同分时偏好更早的发行 —— 原版通常最早
        return weight, -year if year else -9999

    return max(releases, key=score)


def _track_number(release: dict[str, Any], recording_id: str, title: str) -> tuple[str, str]:
    """从发行版里找出这首歌的曲目号与碟号。

    两轮查找：先按 ``recording_id`` 精确匹配（最可靠），再退回按标题比。
    顺序不能反 —— 一张专辑里出现同名曲目（序曲/尾奏各一段）时，按标题匹配
    会取到第一个，而按 id 匹配才能对上正确的那个。

    ``disc_pos`` 用 ``medium.position``（碟号从 1 开始）而不是列表下标：
    下标从 0 开始，写进 ``disc`` 标签会让所有多碟专辑的整体编号错一位。
    """
    media = release.get("media") or []
    for medium in media:
        disc_pos = str(medium.get("position") or 1)
        for track in medium.get("track") or []:
            if recording_id and track.get("id") == recording_id:
                return str(track.get("number") or ""), disc_pos
        # 有些返回体没有 track.id，用标题回退
        for track in medium.get("track") or []:
            if title and (track.get("title") or "").strip().lower() == title.strip().lower():
                return str(track.get("number") or ""), disc_pos
    return "", ""


def _to_candidate(item: dict[str, Any]) -> Optional[MatchCandidate]:
    """把 MusicBrainz 的 recording 条目转成统一的 ``MatchCandidate``。

    占位专辑名（``[unknown]``、``untitled`` 等）一律清空成空串：这些是社区
    填充的空值，写进标签比留空更糟 —— 用户会看到一整个专辑都叫「未知」。

    流派取 ``count`` 最大的那个：MusicBrainz 会返回一串权重不等的标签
    （``rock`` 12 票、``britpop`` 3 票），取首个通常只是最早被加上的那个。
    """
    title = (item.get("title") or "").strip()
    if not title:
        return None
    recording_id = item.get("id") or ""
    release = _pick_release(item) or {}
    track_no, disc_no = _track_number(release, recording_id, title)
    rg = release.get("release-group") or {}
    genres = item.get("genres") or rg.get("genres") or []
    genre = ""
    if genres:
        best = max(genres, key=lambda g: g.get("count", 0) or 0)
        genre = (best.get("name") or "").strip()

    album = (release.get("title") or "").strip()
    if _is_placeholder_album(album):
        album = ""

    return MatchCandidate(
        source="MusicBrainz",
        title=title,
        artist=_artist_name(item),
        album=album,
        albumartist=_artist_name(item),
        date=(release.get("date") or "").strip(),
        genre=genre,
        track=track_no,
        disc=disc_no,
        release_id=release.get("id") or "",
        recording_id=recording_id,
        raw_score=float(item.get("score") or 0) / 100.0,
        note=(rg.get("primary-type") or ""),
    )


def lookup_release(client: HttpClient, release_id: str) -> dict[str, Any]:
    """取完整 release 详情（含 media/track 与厂牌），用于补充信息。"""
    if not release_id:
        return {}
    try:
        return client.get_json(
            f"{BASE}/release/{release_id}",
            params={"fmt": "json", "inc": "recordings+artist-credits+genres"},
            min_interval=MIN_INTERVAL,
        ) or {}
    except NetworkError as exc:
        log.info("MusicBrainz release 查询失败：%s", exc)
        return {}
