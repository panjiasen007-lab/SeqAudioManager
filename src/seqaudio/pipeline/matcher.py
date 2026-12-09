"""多源聚合与置信度评分（需求 3.2.4 / 3.2.5）。

评分思想
--------
置信度 = 源相关度 × w1 + 标题相似度 × w2 + 歌手相似度 × w3
        + 专辑相似度 × w4 + 时长接近度 × w5

低于阈值（默认 0.62）不自动写入，转入「待人工确认」，避免把冷门翻唱/现场版
错误覆盖成原版信息。同名不同版本（live / remix / acoustic）会额外扣分。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Optional

from ..core.model import MatchCandidate, Track
from ..core.text import normalize, similarity
from ..net import aggregator, lrclib
from ..net.http import HttpClient

_PUNCT = re.compile(r"[\s\-_·、,，.。!！?？'\"“”‘’()（）\[\]【】~～]+")
_VERSION_HINTS = (
    "live", "remix", "acoustic", "instrumental", "伴奏", "现场", "翻唱", "dj", "demo",
    "演唱会", "演奏会", "音乐会", "karaoke", "ktv", "remastered", "重制",
)


def duration_score(expected: Optional[float], actual: Optional[float]) -> float:
    """按时长差给 0~1 的相似度分（无信息时给 0.5 中性分）。

    分档而不是线性衰减：时长标签本身就是整秒精度，差 1~2 秒完全可能是
    「前奏静音算不算」的口径差异，线性打分会把这种正常差异当成不匹配。

    未知时长给 0.5 而不是 0：没有信息时不该惩罚候选，否则缺时长的文件
    永远匹配不上（很多本地文件确实没写时长）。
    """
    if not expected or not actual:
        return 0.5  # 未知时给中性分，不奖不罚
    delta = abs(expected - actual)
    if delta <= 2:
        return 1.0
    if delta <= 5:
        return 0.85
    if delta <= 12:
        return 0.6
    if delta <= 30:
        return 0.3
    return 0.0


def version_penalty(title: str, candidate_title: str, candidate_album: str = "") -> float:
    """曲目本身没有版本标记、候选却是现场/翻唱/演唱会版本时扣分。

    专辑名同样参与判断 —— MusicBrainz 里「某某演唱会」「DUO 2010」这类现场专辑
    的曲目名往往与原版完全一致，只看标题会把现场版错判成原版。
    """
    base = normalize(title)
    for hint in _VERSION_HINTS:
        in_title = hint in normalize(candidate_title)
        in_album = hint in normalize(candidate_album)
        if (in_title or in_album) and hint not in base:
            return 0.18
    return 0.0


@dataclass
class ScoreWeights:
    source: float = 0.34
    title: float = 0.28
    artist: float = 0.20
    album: float = 0.10
    duration: float = 0.08


@dataclass
class MatchResult:
    candidate: Optional[MatchCandidate] = None
    candidates: list[MatchCandidate] = field(default_factory=list)
    confidence: float = 0.0
    accepted: bool = False
    lyrics: Optional[lrclib.LyricsResult] = None
    reason: str = ""


class Matcher:
    """把一首 Track 解析成「最佳候选 + 置信度 + 歌词」。"""

    def __init__(
        self,
        client: HttpClient,
        *,
        threshold: float = 0.62,
        use_musicbrainz: bool = True,
        use_coverart: bool = True,
        use_lrclib: bool = True,
        use_itunes: bool = True,
        use_netmusic: bool = True,
        use_qqmusic: bool = True,
        weights: Optional[ScoreWeights] = None,
        metadata_order: Optional[tuple[str, ...]] = None,
        lyrics_order: Optional[tuple[str, ...]] = None,
        cover_order: Optional[tuple[str, ...]] = None,
    ):
        """构造匹配器：注入 HTTP 客户端 + 各源开关 + 权重与阈值。

        各源开关逐个具名传参而不是塞一个配置对象：调用方（pipeline.processor）
        只关心「这一批启用了哪些源」，传 settings 会让 matcher 反向依赖 core.config。

        ``weights or ScoreWeights()``：默认权重在类里集中定义，
        调用方只在测试里需要覆盖它。
        """
        self.client = client
        self.threshold = threshold
        self.use_mb = use_musicbrainz
        self.use_cover = use_coverart
        self.use_lrclib = use_lrclib
        self.use_itunes = use_itunes
        self.use_netmusic = use_netmusic
        self.use_qqmusic = use_qqmusic
        self.weights = weights or ScoreWeights()
        #: 用户自定义的接力顺序（``None`` = 用 aggregator 的内置默认顺序）。
        #:
        #: 与 ``use_*`` 正交：开关决定「这个源能不能用」，顺序决定「能用的话先试谁」。
        #: 传 ``None`` 而不是在这里兜默认值：默认顺序的唯一真值在 aggregator，
        #: 在两层各写一份迟早会不一致。
        self.metadata_order = metadata_order
        self.lyrics_order = lyrics_order
        self.cover_order = cover_order

    # ------------------------------------------------------------ 检索

    def query(self, title: str, artist: str, album: str, duration: Optional[float]) -> list[MatchCandidate]:
        # 多源接力：网易云 → QQ 音乐 → MusicBrainz → iTunes，任何一个「像这首歌」即停。
        # 每个源失败都静默切换，不会因为单个源失效而让整批曲目都匹配不上。
        # duration 传下去让聚合层能按时长救回改过名的版本、也能挡掉明显无关的结果。
        """多源接力检索元数据（网易云 → QQ → MusicBrainz → iTunes）。

        接力而非并集：并集要等最慢的源返回，接力能在第一个像样的结果处就停，
        在几百首的批量匹配里这个差别是分钟级的。

        ``duration`` 必须传下去：聚合层用它救回改过名的版本（时长几乎一致
        但标题不同），也用它挡掉明显无关的结果。
        """
        return aggregator.search_metadata(
            self.client,
            title,
            artist,
            album,
            duration=duration,
            use_mb=self.use_mb,
            use_itunes=self.use_itunes,
            use_netmusic=self.use_netmusic,
            use_qqmusic=self.use_qqmusic,
            order=self.metadata_order,
        )

    def score(self, track: Track, candidate: MatchCandidate, album_hint: str = "") -> float:
        """给一个候选打 0~1 的综合分（标题/歌手/专辑/时长/源分数加权）。

        ``s_artist`` / ``s_album`` 缺失时给 0.6 中性分而不是 0：大量本地文件
        没有歌手或专辑标签，给 0 会让这些曲目永远低于阈值、全部转「待确认」。

        目录推断的专辑（``album_hint``）单独加减分而不是调大 album 权重：
        它是很强的先验（整批同属一张专辑），但权重一调大就会让「专辑名相似
        但其实是别的唱片」也被拉上来。分别给 +0.14 / +0.05 / -0.06 三档，
        命中加分、模糊小加、明确冲突减分。

        末尾 ``max(0.0, min(1.0, total))``：版本惩罚可能把分数压到负数，
        超出 [0,1] 的置信度会污染下游的阈值判断与百分比显示。
        """
        w = self.weights
        probe_title = track.working.title or track.original.title or track.path.stem
        probe_artist = track.working.artist or track.original.artist
        probe_album = track.working.album or track.original.album or album_hint

        s_title = similarity(probe_title, candidate.title)
        s_artist = similarity(probe_artist, candidate.artist) if probe_artist else 0.6
        s_album = similarity(probe_album, candidate.album) if probe_album else 0.6
        s_dur = duration_score(track.info.duration, candidate.duration)
        total = (
            w.source * max(candidate.raw_score, 0.5)
            + w.title * s_title
            + w.artist * s_artist
            + w.album * s_album
            + w.duration * s_dur
        )

        # 目录名推断出的专辑是极强的先验：命中就大幅加分，明确冲突就减分。
        # 权重只有 0.10 的 album 项不足以压过 live/合集的干扰，
        # 这里单独给一个加减项，让「整批属于同一张专辑」这个事实起作用。
        if album_hint:
            hint_sim = similarity(album_hint, candidate.album) if candidate.album else 0.0
            if hint_sim >= 0.80:
                total += 0.14
            elif hint_sim >= 0.55:
                total += 0.05
            elif candidate.album and hint_sim < 0.30:
                total -= 0.06

        total -= version_penalty(probe_title, candidate.title, candidate.album)
        return max(0.0, min(1.0, total))

    def rank(
        self,
        track: Track,
        candidates: Iterable[MatchCandidate],
        album_hint: str = "",
    ) -> list[MatchCandidate]:
        """给全部候选打分并按置信度降序返回（就地写入 ``candidate.confidence``）。

        就地写而不是返回新对象：下游的候选对话框与「一键确认」都直接读
        ``candidate.confidence`` 做显示与排序，另存一份映射需要处处同步。
        """
        scored = list(candidates)
        for candidate in scored:
            candidate.confidence = self.score(track, candidate, album_hint)
        scored.sort(key=lambda c: c.confidence, reverse=True)
        return scored

    # ------------------------------------------------------------ 主流程

    def match(self, track: Track, *, need_lyrics: bool = True, album_hint: str = "") -> MatchResult:
        """主流程：检索 → 打分排序 → 组装 ``MatchResult``（按需补歌词）。

        检索条件里的专辑只取「文件自带标签」的那份，不用目录推断的
        ``album_hint``：把它当检索条件会把其他发行版直接滤掉，反而可能
        一首候选都搜不到（打分的先验与检索的过滤是两件事）。
        """
        title = track.working.title or track.original.title or track.path.stem
        artist = track.working.artist or track.original.artist
        # 检索时只在「文件自带专辑标签」的情况下加 release 限定；
        # 目录推断的专辑只用于打分 —— 用它做检索条件会把其他发行版直接滤掉，
        # 反而可能一首候选都搜不到
        album_for_query = track.working.album or track.original.album

        candidates = self.query(title, artist, album_for_query, track.info.duration)
        candidates = self.rank(track, candidates, album_hint)
        result = MatchResult(candidates=candidates)

        if not candidates:
            result.reason = "联网未找到候选"
        else:
            best = candidates[0]
            result.candidate = best
            result.confidence = best.confidence
            result.accepted = best.confidence >= self.threshold
            if not result.accepted:
                result.reason = f"最高置信度 {best.confidence:.0%} 低于阈值 {self.threshold:.0%}"

        if result.accepted and result.candidate and self.use_cover:
            cand = result.candidate
            if not cand.cover:
                data, mime = aggregator.fetch_cover(
                    self.client, cand, use_coverart=self.use_cover, use_remote=True,
                    order=self.cover_order,
                )
                if data:
                    cand.cover, cand.cover_mime = data, mime
                else:
                    # 候选没有可用的封面来源（无 release_id、无 cover_url）时，
                    # 用「专辑名 + 歌手」独立再搜一张兜底，避免单曲封面留空。
                    data, mime, _src = aggregator.fetch_album_cover(
                        self.client,
                        title,
                        artist,
                        album_for_query,
                        use_itunes=self.use_itunes,
                        use_netmusic=self.use_netmusic,
                        use_qqmusic=self.use_qqmusic,
                    )
                    if data:
                        cand.cover, cand.cover_mime = data, mime

        if need_lyrics and self.use_lrclib:
            target = result.candidate if result.accepted else None
            lyr_title = (target.title if target else title)
            lyr_artist = (target.artist if target else artist)
            lyr_album = (target.album if target else album_for_query)
            result.lyrics = aggregator.fetch_lyrics(
                self.client,
                lyr_title,
                lyr_artist,
                lyr_album,
                track.info.duration,
                use_lrclib=self.use_lrclib,
                use_netmusic=self.use_netmusic,
                use_qqmusic=self.use_qqmusic,
                order=self.lyrics_order,
            )
            if result.lyrics is None and artist:
                result.lyrics = lrclib.search_lyrics(self.client, title, "", track.info.duration)
        return result

