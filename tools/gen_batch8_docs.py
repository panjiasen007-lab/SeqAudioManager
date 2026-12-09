"""生成最后一批（58 处）docstring 的 JSON 规格（批 8）。"""

from __future__ import annotations

import json
from pathlib import Path

SPEC: dict[str, dict[str, str]] = {}


def add(path: str, mapping: dict[str, str]) -> None:
    SPEC.setdefault(path, {}).update(mapping)


# ------------------------------------------------------------------ net/
add('src/seqaudio/net/aggregator.py', {
    'accept': '''判断某个源的候选是否「够像这首歌」——三道关按可信度从高到低。

1) 标题像 + 歌手像：最可靠，直接收；
2) 标题像但歌手不同：只在时长吻合（±3 秒）时放行 —— 合唱/翻唱常写成
   不同艺名，但有时间对得上作保；
3) 标题不像：只在时长几乎一致时放行 —— 改过名的版本靠时长救回。

用 ``similarity_strict`` 而不是评分那边的宽容版：评分允许「同长度中文」
的兜底，但**选源**不能 —— 否则「旧朋友」会把「给朋友」当成命中，
正确的源反而轮不到，整批匹配会稳定地错到另一个源上。''',
    'keep_as_fallback': '''判断某个候选能否进「备胎池」（歌名至少对得上）。

整批原样带回会把《偷心》《吻别》这种搜错的热门歌一起塞给评分层，
等于没校验 —— 备胎池存在的意义是「当前源都不像时还能试试别的」，
而不是「什么都留着」。''',
    '_download_remote': '''下载远程封面字节并嗅探 MIME（失败返回 ``(None, "")``）。

``attempts=1`` 且 ``timeout=6.0``：封面是「有则加分、没有也能用」的
装饰项，重试与长超时会拖慢整批处理，性价比极低。

``len(data) <= 128`` 视为无效：部分 CDN 对不存在的图返回一个极短的
错误页（HTTP 200），不去掉这个坑会让封面列出现一堆「有封面」的空图。

MIME 靠字节嗅探而不是信任响应头：这些第三方接口的 ``Content-Type``
经常是错的或者干脆是 ``application/octet-stream``。''',
})

add('src/seqaudio/net/artist.py', {
    'deezer_artist_photo': '''从 Deezer 搜歌手照片（返回字节与 MIME）。

``q`` 用「歌手名」而不是精确 id：Deezer 的 search 接口按名字查最简单，
歌手名的歧义交给后续的相似度过滤。

``attempts=2`` 比封面下载多一次：这是整批里唯一为「整张专辑找兜底图」
的请求，失败会让一整批曲目没有封面，值得多试一次。''',
    'netmusic_artist_photo': '''从网易云搜歌手照片（``type=100`` 表示歌手）。

``type=100`` 是网易云的固定魔法值（1 单曲 / 10 专辑 / 100 歌手 / 1000 歌单），
写错会搜到歌而不是人，然后拿一张专辑封面当歌手照。''',
})

add('src/seqaudio/net/coverart.py', {
    'cover_for_release_group': '''按 release-group id 取 500px 正面封面（CAA）。

用 release-group 而不是 release：同一张专辑有几十个发行版（各国、各年份、
各介质），按 group 查能命中率最高，也避免「同一张专辑不同版本封面不一」。''',
    'has_cover': '''探测某个 release 是否有封面（不下载完整图）。

取 ``front-250`` 缩略图而不是原图：只判存在性，250px 已经足够，
流量与耗时都小一个数量级。''',
})

add('src/seqaudio/net/itunes.py', {
    '_to_candidate': '''把 iTunes 的 track 条目转成统一 ``MatchCandidate``。

``trackName`` 与 ``artistName`` 缺一即丢弃：iTunes 的搜索会返回播客、
有声书，它们的字段命名不同（``collectionName`` / ``artistName`` 为空），
不过滤会让元数据被写成播客名。

``releaseDate`` 截前四位当年份：它返回的是完整 ISO 时间
（``2011-05-06T07:00:00Z``），直接写进 ``date`` 标签会让所有播放器显示
一串时间戳。''',
    'search': '''按「歌名 + 歌手」检索 iTunes，返回候选列表。

不指定 ``country``（默认美国商店）：实测 CN 商店对中文曲目几乎无结果，
而 US 商店反而有大量中文条目（含翻唱），作为兜底源更实用。

``limit=8`` 与其他源的 6/5 不同：iTunes 对同一首歌会返回大量现场版、
Remaster 版，候选池小一点才不至于一屏都是同一首歌的不同版本。''',
    'cover': '''下载 iTunes 的封面图（``artworkUrl100`` 换大图后请求）。

参数里的 URL 由调用方负责把 ``100x100bb`` 替换成 ``600x600bb``：
拼 URL 属于该源的协议细节，放在这里会让本函数的签名变成一个
「iTunes 专用」的形状。''',
})

add('src/seqaudio/net/lrclib.py', {
    'LyricsResult.text': '''歌词正文：优先带时间轴的 ``synced``，没有才用纯文本。''',
    'LyricsResult.is_synced': '''是否带时间轴（决定界面上能不能做逐行高亮跟随）。''',
    '_to_result': '''把 LRCLIB 的响应体转成 ``LyricsResult``；两种歌词都没有时返回 ``None``。

``synced`` 与 ``plain`` 都保留：同一首歌可能只有纯文本，界面在
「能跟唱」与「至少能看」之间要能退化，只留一种会丢掉这个能力。''',
    'search_lyrics': '''按歌名/歌手/时长检索歌词（GET 精确匹配优先，失败再 search）。

``BREAKER.allow()`` 是熔断器前置检查：这个接口在连续失败后会被封 IP，
熔断比「每次重试都失败」对用户更友好（批量处理时能省下几百次超时等待）。

``duration`` 参与排序而不是检索：LRCLIB 的检索按文本，时长用来在
多个同名结果里挑正确的那一版。''',
    'search_lyrics.rank': '''候选排序键：带时间轴 > 标题精确命中 > 时长更接近。

返回元组而不是单一分数：三项的优先级是严格顺序关系（先要有时间轴，
再要求标题对，最后才比时长），加权求和会让「时长极接近但标题错了」
的候选压过正确项。

``-delta`` 取负：``sorted`` 是升序，时长差越小越该排前面。
无时长信息时给 99 而不是 0，避免「缺数据」被当成「完美匹配」。''',
})

add('src/seqaudio/net/netmusic.py', {
    '_to_candidate': '''把网易云歌曲条目转成 ``MatchCandidate``（字段类型全做防御）。

``album`` / ``artists`` 都先判类型再用：这个接口在不同版本里返回过
``None``、``dict``、``list`` 三种形态，直接下标会抛 TypeError
把整批检索打断。

歌手用 ``" / "`` 连接而不是取第一个：合唱曲目只留首位会让标签丢掉另一半
信息，而 ``" / "`` 是 MusicBrainz/iTunes 都认的通用分隔约定。''',
    'search': '''按「歌名 + 歌手」检索网易云，返回候选列表。''',
    'search.delta': '''候选与目标时长的差值（缺时长时给 999 排到最后）。

999 而不是 0：``sorted`` 升序，0 会让「没有时长信息」的候选排在最前，
而它们恰恰是最不可信的一批。''',
})

add('src/seqaudio/net/qqmusic.py', {
    '_headers': '''QQ 音乐接口需要的请求头（只要求 Referer）。

只带 Referer 不带 User-Agent：实测这个接口校验 Referer 域名，
UA 随便（缺省 UA 也能过），少一个头就少一处需要跟着网站改的地方。''',
    '_to_candidate': '''把 QQ 音乐条目转成 ``MatchCandidate``（兼容新旧两种字段名）。

``new_json=1`` 的返回用 ``title``，老格式用 ``songname``，还有接口回
``name``，三个都试：这个接口的字段名随客户端版本变过好几次，
只认一个会让某次服务端升级后整批匹配全部失败。''',
    'search': '''按「歌名 + 歌手」检索 QQ 音乐，返回候选列表。''',
})

# ------------------------------------------------------------------ pipeline/covers.py
add('src/seqaudio/pipeline/covers.py', {
    'CoverSummary.text': '''一行汇总文案（文件夹数 / 生成 / 已有 / 失败 + 三种来源明细）。

括注里把「内存 / 专辑 / 歌手」三个来源分开计数：用户看到「生成 40」
却不知道有多少是拿歌手照凑的，而这两者的质量差别很大。''',
    '_group_by_folder': '''按所在目录把曲目分组（跳过不支持/跳过/失败的行）。

跳过三种状态：这些曲目连元数据都没读出来，拿它们的专辑名去搜封面
只会搜到一堆无关结果，最后往文件夹里放一张错图。

``except OSError`` 包住 ``track.path.parent``：Windows 上路径过长时
取父目录本身就会抛异常。''',
    '_first_nonempty': '''取组内第一条非空的字段值（专辑名/歌手名用）。

按列表顺序取首个而非「投票」：封面是按文件夹生成的，同一目录里
专辑名不一致通常是脏数据，取第一条与用户看到的列表顺序一致，
比统计众数更好解释。''',
    '_make_one': '''为单个文件夹生成一张封面（内存 → 专辑封面 → 歌手照 三级回退）。

三级回退的顺序不能改：内嵌封面最准（就是这张专辑的），其次是按专辑名
搜到的封面，最后才是歌手照（肯定不是这张专辑，但至少是这个人）。
反过来会把大量专辑封面换成歌手头像。

返回 ``bool`` 表示是否真的写出了文件，供汇总计数用。''',
})

# ------------------------------------------------------------------ player/
add('src/seqaudio/player/__init__.py', {
    '__dir__': '''``dir(player)`` 的结果：真实全局名 + 全部惰性导出的名字。

必须合并 ``_LAZY_EXPORTS``：惰性导入的符号在模块 ``__dict__`` 里不存在，
不补进 ``__dir__`` 的话 IDE 补全与 ``from player import *`` 都会漏掉它们。''',
})

add('src/seqaudio/player/constants.py', {
    'OutputMode.i18n_key': '''输出模式的翻译键（``dev_mode_shared`` 等）。

键由枚举 value 拼出来而不是手写映射表：新增一档模式时只要 value 命名
守规范就自动有键，忘了加映射表才是这类代码最常见的漏翻译原因。''',
    'PlayMode.i18n_key': '''播放模式的翻译键（``pl_mode_sequential`` 等）。''',
    'StageStatus.i18n_key': '''信号路径状态的翻译键（``sig_status_changed`` 等）。

``.lower()``：枚举 value 是 ``CHANGED`` 这种大写常量，而翻译表的键
统一用小写，在这里转一次省得每个调用点各写一遍。''',
})

add('src/seqaudio/player/dsp.py', {
    'GainStage.process': '''就地乘增益（不分配新数组，零拷贝）。

``buf *= np.float32(...)`` 而不是 ``buf = buf * g``：回调线程里每秒要跑
几十次，每次分配一个新数组会持续制造垃圾并可能触发 GC 停顿 ——
在音频回调里一次 GC 停顿就是一个可闻的爆音。

静音走 ``buf.fill(0)`` 而不设增益为 0：直接填零少一次浮点乘法，
且不会被 ``-inf dB`` 这种边界值污染。''',
    'DspChain.block_frames': '''当前回调块长（帧）。

EQ 的滤波器按块处理，块长在运行期会随设备/缓冲设置变化，
滤波器必须据此重建状态（否则会用到上一块长的残留样本）。''',
    'DspChain.set_eq_enabled': '''开关 EQ 环节（运行中可切）。

只转发给 ``eq`` 而不动其他环节：音量与旁路是独立的两级，
把「关 EQ」实现成「整链旁路」会让用户关了 EQ 之后连音量都失效。''',
})

add('src/seqaudio/player/session.py', {
    '_utc_now_text': '''带本地时区偏移的 ISO 时间戳（精确到秒）。

``astimezone()`` 把 UTC 转成本地时区并带上偏移量：用户看会话文件时
能直接对上自己机器的时间，同时保留时区信息便于跨时区排查。

``timespec="seconds"``：会话不需要毫秒精度，短一点的文件更好读。''',
    'PlaybackSession.to_dict': '''序列化成可 JSON 化的字典（写盘用）。

``saved_at`` 缺失时现补一个时间戳：会话可能是「恢复失败后重新保存」的
产物，没时间戳的文件在排障时无法判断是哪个版本写的。

``version`` 必须写进去：读档时要靠它决定走哪套迁移逻辑，
不带版本号的会话文件只能靠猜字段。''',
    'PlaybackSession.is_empty': '''会话是否为空（没有队列可恢复）。

用它而不是直接 ``len(session.tracks) == 0``：空会话还可能是「有队列
但长度为 0」与「根本没存过」两种情况，判空入口集中在这里便于以后扩展。''',
})

# ------------------------------------------------------------------ ui/
add('src/seqaudio/ui/delegate.py', {
    'TrackDelegate.paint': '''绘制一个单元格：先让样式画背景，再自绘内容。

``opt.text = ""`` 是关键一步：``drawControl`` 会连同文字一起画，
不清空的话自绘文字下面会压着一层样式文字（看起来像重影）。

背景（交替行色 / 选中 / 悬停）必须交给 ``drawControl`` 而不是自己填色：
这些状态的配色来自 QSS，自己填的话换主题后表格背景不会跟着变。''',
})

add('src/seqaudio/ui/disclaimer.py', {
    'DisclaimerDialog.__init__': '''使用须知对话框（首次启动强制阅读，模态）。

``setModal(True)``：这是合规性的阅读确认，必须挡住主窗口，
否则用户可以在没同意的情况下直接操作主界面。''',
    'DisclaimerDialog.acceptance_stamp': '''生成一条接受记录（``v1.0@时间``）。

带版本号：须知内容改版后要让用户重新确认，靠前缀就区分得出来；
不带版本号的话，老用户升级后会被旧记录直接跳过。

精确到分钟：足够判断「什么时候同意的」，也不必写秒。''',
    'DisclaimerDialog.is_accepted': '''判断保存的记录是否已满足本轮确认（前缀匹配 ``v1.0``）。

只比前缀不比全文：``stamp`` 里带时间戳，全等比较永远不会命中。
换版本时改这里的常量即可让所有用户重新确认。''',
})

add('src/seqaudio/ui/inspector.py', {
    'InspectorPanel.__init__': '''构建右侧「曲目详情」面板（空态 + 可滚动的信息区）。

空态与滚动区互斥显示：选中前显示一句引导，选中后整体切换成详情，
比「显示一堆空字段」清楚得多。''',
    'InspectorPanel._apply_theme_styles': '''按当前主题重刷面板内各标签的内联样式。

这些标签的配色来自 ``theme`` 常量而非 QSS 类：详情面板的文字层级
（标题/歌手/专辑/附加信息）需要在同一块区域里精确控制明度，
用 QSS 选择器写会侵入全局样式表。

因此切主题后必须调这个函数 —— QSS 重设不会覆盖已设的内联样式，
不重刷面板会停留在旧主题的配色上。''',
    'InspectorPanel.set_track': '''切换要展示的曲目（``None`` 显示空态）。

传 ``None`` 时只切可见性就返回：空态下继续走后面的字段填充会
在已隐藏的控件上写一堆旧数据，下次显示时先闪一下旧内容。''',
    'InspectorPanel.refresh': '''按当前曲目重绘（编辑标签、匹配结果回来之后调）。''',
    'InspectorPanel._render_cover': '''渲染封面：有内嵌图就显示，没有则回到占位。

``loadFromData`` 失败时**不清掉**旧样式：损坏的封面数据不该让整个
封面区域变成一块无边框的空白（看起来像布局坏了），保持占位更稳。''',
})

add('src/seqaudio/ui/player_bridge.py', {
    'PlayerBridge.set_eq_enabled': '''开关均衡器（转发到引擎，异常由 ``_safe`` 兜住）。

所有对引擎的调用都走 ``_safe``：引擎在切换设备/关闭过程中会短暂不可用，
裸调用会抛异常到 UI 线程，表现为「点一下均衡器按钮就报错弹窗」。''',
})

add('src/seqaudio/ui/player_queue.py', {
    'QueueTable.count': '''队列长度（行数）。

用 ``rowCount()`` 而不是 ``len(model.items())``：后者要构造一份完整
拷贝，在几千首的队列里每次刷新都拷一遍是纯浪费。''',
    'QueueTable.items': '''当前队列项的拷贝列表（供写会话、去重判断用）。

返回拷贝而非内部列表：调用方常对它做排序/删除，直接给内部列表
会让 UI 在毫无察觉的情况下被改。''',
    'QueueTable.total_seconds': '''队列总时长（秒，累加自身时长）。''',
})

add('src/seqaudio/ui/theme.py', {
    '_status_colors': '''状态文本 → ``(前景色, 背景色)`` 的映射表。

背景色用 ``_rgba(同色, 0.14)`` 生成而不是手写色值：状态胶囊的底色
必须与文字同源同色相，只调透明度；手写两套色值在换主题时必然漂移。

键是状态的中文原文：状态文本在 core 层就是中文（视为稳定契约），
这里直接当键用，省掉一层枚举映射。''',
    'build_qss': '''按调色板生成整份 QSS 文本。

字体从 ``fonts.ui_css()`` / ``fonts.mono_css()`` 取而不是写死字体名：
字体是可配置的（界面字体/数据字体），写死会让设置面板里的字体选项失效。

整份 QSS 一次性生成并 ``setStyleSheet`` 应用：Qt 对每条规则都要重新
匹配选择器，逐控件设样式在几百个控件时会有明显的启动延迟。''',
    'is_light': '''主题是否为浅色（用于原生标题栏、图标反色等判断）。

未知主题名返回 ``False``（按深色处理）：程序默认主题是深色，
拿不到调色板时按深色处理与默认体验一致，不会出现白底白字的瞬间。''',
})

add('src/seqaudio/ui/win_effects.py', {
    'apply_dark_titlebar._set': '''调用 ``DwmSetWindowAttribute`` 设置一个窗口属性。

包成闭包是因为 DWM 的每个属性都要构造一个 ``c_int`` 并传指针，
属性值不匹配时 API 会返回非零错误码 —— 这里不检查返回值：
标题栏配色属于外观增强，失败（旧系统/被禁用 DWM）应当静默降级。''',
})

add('src/seqaudio/ui/spectrum.py', {
    'SpectrogramCanvas.mouseDoubleClickEvent': '''双击左键重置为完整视图（瀑布图）。

``self._db is None`` 时不重置：没有数据时重置只会重绘一张空画布，
用户会以为「双击把图弄没了」。''',
    'SpectrumCanvas.mousePressEvent': '''按下左键开始拖动平移（限定在绘图区内）。

``self._plot_rect().contains(...)`` 必须判断：点在坐标轴标签或边距上
不该进入拖动态，否则用户点一下轴标签、鼠标一动整张图就平移了。''',
    'SpectrumCanvas.mouseReleaseEvent': '''松开左键结束拖动并把光标恢复成张开的手。''',
    'SpectrumCanvas.mouseDoubleClickEvent': '''双击左键重置为完整视图（频谱图）。''',
    '_AnalyzeWorker.__init__': '''记录要分析的曲目（线程启动时不再碰 UI 状态）。

只存 ``Track`` 引用不拷贝字段：分析要同时读 path 与 info，
拷字段容易在两者之间漏掉一个。''',
})


def main() -> None:
    out = Path('tools/docs_batch8.json')
    out.write_text(json.dumps(SPEC, ensure_ascii=False, indent=2), encoding='utf-8')
    print('写入 ' + str(out) + '，共 ' + str(sum(len(v) for v in SPEC.values())) + ' 条')


if __name__ == '__main__':
    main()
