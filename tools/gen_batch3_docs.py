"""生成 core/health.py、net/musicbrainz.py、core/authenticity.py 的 docstring 规格。"""

from __future__ import annotations

import json
from pathlib import Path

SPEC: dict[str, dict[str, str]] = {}

# ---------------------------------------------------------------- core/health.py
H = 'src/seqaudio/core/health.py'
health: dict[str, str] = {}

health['HealthReport.count'] = '''按类目统计问题条数（同一曲目可以同时命中多个类目）。

类目是字符串而不是枚举：这些值是给人看的报表栏目标题，直接复用中文标题
省掉一层映射，也不必为每个新检查项改枚举定义。'''

health['HealthReport.fake_count'] = '''「假无损」总数 = 明确假无损 + 低规格假无损。

低规格单独归一类是为了让用户能区分「被有损转码」「被人为降位深/降采样」
两种不同的骗法，但顶层的「假无损」计数必须把两者合并，否则报表上的
总数会小于「假无损 + 低规格」之和，用户会怀疑统计错了。'''

health['HealthReport.low_spec_count'] = '''低规格假无损的数量（采样率/位深低于标称值，但频谱未见有损转码痕迹）。'''

health['HealthReport.unanalysed_count'] = '''尚未鉴定与无法判定的合计。

两者在行动建议上是同一件事（都需要再跑一遍鉴定），所以合并成一个数字；
分开展示只会让用户多问一句「这两个有什么差别」。'''

health['HealthReport.redundant_bytes'] = '''重复组里被判为「多余」的那部分体积总和（每组按 n-1 份计）。'''

health['_normal'] = '''把文本归一化成可比较的骨架：小写 + 去掉空白与常见分隔符号。

只去符号不转全角/繁简：这一步是「同一份文字被不同工具写成不同样子」的
最小对齐，繁简与全半角差异交给相似度算法容忍，硬转会在误改字的边缘反复
出错（例如「著」与「着」并不是简单的简繁映射）。'''

health['_filename_mismatch'] = '''判断「歌名标签」与「文件名」是否差异过大（疑似标签写串）。

先剥掉文件名开头的曲目序号再比：``01. 七里香`` 与标签里的 ``七里香``
是同一条信息，不剥序号会制造大量假警报。

``a in b or b in a`` 直接判为一致：文件名常带歌手/专辑前缀
（``周杰伦 - 七里香``），包含关系说明信息对得上，不该报错。

阈值 0.55 偏宽松：这里的目标是「找出明显写错的行」，不是做精算，
误报比漏报更烦人 —— 用户会在几百条假警报里失去信任。'''

health['_group_albumartist_issues'] = '''找出「同一目录同一专辑出现多个专辑艺术家」的情况。

分组键是 ``(目录, 专辑名)`` 而不是只按专辑名：``Greatest Hits`` 这种专辑名
在几十个歌手身上都存在，只按专辑名分组会把完全不同唱片混成一组。

``names.discard("")`` 后再判断数量：有曲目的专辑艺术家是空的（合辑常见），
把空串算作一种「不同写法」会让每张合辑都报警，而空格本身不是矛盾。'''

health['HealthReport.cancelled'] = '''线程取消检查的薄封装：没有传入 ``cancel`` 时恒为 ``False``。

包一层而不是到处写 ``cancel and cancel()``：检查点分布在十几处循环里，
少写一次判空就会在无取消回调时抛 ``TypeError``。'''

SPEC[H] = health

# ---------------------------------------------------------------- net/musicbrainz.py
M = 'src/seqaudio/net/musicbrainz.py'
mb: dict[str, str] = {}

mb['_looks_compilation'] = '''按关键词猜这是不是精选集/合辑（用于给发行版降权）。

拼起来一次性判断而不是逐个文本判断：关键词可能分散在标题与发行版名里
（``某某乐队 精选`` + ``Best of ...``），分开判会漏掉组合证据。'''

mb['_escape'] = '''转义 Lucene 查询里的特殊字符，并去掉双引号。

双引号直接删而不是转义：这些查询字段本身就用 ``"..."`` 包成 phrase，
值里再出现一个引号会把 phrase 提前截断，整个查询语法崩溃（表现为接口
返回 400 而不是空结果，更难排查）。

用 ``sub(r"\\\\\\1", ...)`` 反斜杠转义而不是加引号：MusicBrainz 的 search
接口基于 Lucene，反斜杠是它的标准转义方式。'''

mb['_has_cjk'] = '''判断字符串是否含中日韩统一表意文字。

用码点区间而不是 ``isalpha()``：后者对中文也返回 ``True``，无法区分
「需要去掉 artist 限定重查」的中文名与英文名（英文名精确匹配通常有效）。'''

mb['build_query'] = '''拼 MusicBrainz 的 recording 检索式：标题 + 歌手 + 专辑，AND 连接。

三个字段都包成 phrase（``recording:"..."``）：不带引号的裸词会被分词，
``The Wall`` 会被拆成 ``The`` 与 ``Wall`` 两个词分别匹配，返回一堆无关结果。

末尾的 ``or`` 分支在理论上是死代码（title 为空时调用方已提前返回），
但保留它让函数对任何输入都产出合法查询串，不必依赖调用方的提前检查。'''

mb['_artist_name'] = '''把 ``artist-credit`` 数组拼成完整艺术家串。

``joinphrase`` 必须保留：``A feat. B``、``A & B``、``A vs. B`` 的区别
全在这个连接词里，丢了之后所有合作曲目都变成 ``AB`` 这样的连写。

兼容 ``credit`` 是纯字符串的情况：MusicBrainz 在部分接口版本里直接返回
名字字符串，只处理 dict 会抛 AttributeError 把整批检索弄断。'''

mb['_track_number'] = '''从发行版里找出这首歌的曲目号与碟号。

两轮查找：先按 ``recording_id`` 精确匹配（最可靠），再退回按标题比。
顺序不能反 —— 一张专辑里出现同名曲目（序曲/尾奏各一段）时，按标题匹配
会取到第一个，而按 id 匹配才能对上正确的那个。

``disc_pos`` 用 ``medium.position``（碟号从 1 开始）而不是列表下标：
下标从 0 开始，写进 ``disc`` 标签会让所有多碟专辑的整体编号错一位。'''

mb['_to_candidate'] = '''把 MusicBrainz 的 recording 条目转成统一的 ``MatchCandidate``。

占位专辑名（``[unknown]``、``untitled`` 等）一律清空成空串：这些是社区
填充的空值，写进标签比留空更糟 —— 用户会看到一整个专辑都叫「未知」。

流派取 ``count`` 最大的那个：MusicBrainz 会返回一串权重不等的标签
（``rock`` 12 票、``britpop`` 3 票），取首个通常只是最早被加上的那个。'''

mb['search_recordings._run'] = '''发一次检索请求并把结果转成候选列表（已按源分数降序）。

网络异常与解析异常分开捕获：``NetworkError`` 是预期内的（超时/限流），
记 info 级；其余异常记 warning —— 后者往往意味着接口返回体结构变了，
需要在日志里被看见，但不该把整批匹配打断。'''

mb['_pick_release.score'] = '''给候选发行版打权重分，返回 ``(权重, -年份)`` 供 ``max`` 取优。

加权的每一项都对应一类真实的错配：有曲目表 +3（说明是正式发行而不是
只挂了名字的空壳），有日期 +2，类型是 album/ep +3；而 compilation/live/
remix/soundtrack 各 -4、``secondary-types`` 命中同类再 -3、标题像合辑 -5、
专辑名是占位符 -6。把这些信号叠起来，现场版与精选集才会被稳定压到后面。

第二项返回 ``-year`` 而不是 ``year``：``max`` 取最大，想让年份**更早**的
优先就得取负。无年份时给 ``-9999`` 让它排在最后（没日期的条目通常信息不全）。'''

SPEC[M] = mb

# ---------------------------------------------------------------- core/authenticity.py
A = 'src/seqaudio/core/authenticity.py'
auth: dict[str, str] = {}

auth['ffmpeg_available'] = '''本机是否可用 ffmpeg（随包 / imageio-ffmpeg / 系统 PATH 三处任一）。

用「能不能拿到可执行路径」判断而不是尝试调用一次：调用要起进程，
在鉴定的前置检查里做一遍会让按钮有明显的卡顿感。'''

auth['group_of'] = '''把具体判定结论归到四组之一：真无损 / 假无损 / 可疑 / 未鉴定。

具体结论有七八种（假无损、假 DSD、升频、升位深、无法判定……），
但界面的筛选胶囊只有四组。归组逻辑放在 core 而不是 UI：筛选、统计、
报表都要用它，任何一处各写一份都会让胶囊上的数字与实际筛出的行数对不上。'''

auth['AuthenticityResult.is_true_lossless'] = '''结论是否为「真无损」或「真 DSD」。

DSD 也算真无损：DSD 本身是有损于原始模拟信号的编码，但在本工具的语境里
「真假」指的是「有没有被 PCM 有损转码冒充」，DSD 直出不存在这个问题。'''

auth['AuthenticityResult.is_suspicious'] = '''结论是否属于「可疑」（假无损 / 疑似 / 假 DSD / 升频 / 升位深）。

与 ``is_true_lossless`` 不是互补关系：还有「无法判定」这一档，
既不真也不可疑，所以两个属性都写成白名单而不是互相取反。'''

auth['AuthenticityResult.text'] = '''给人看的短结论。

``VERDICT_UNKNOWN`` 时回落到 ``error``：只说「无法判定」而不说为什么
（缺 ffmpeg、解码失败、时长太短）等于什么也没告诉用户。'''

auth['AuthenticityResult.detail_text'] = '''结论的依据说明（写进日志、报表与隔离区记录）。

低规格走 ``reasons`` 拼接：降采样与降位深可以同时成立，只报第一条会
让用户改完采样率再跑一遍才发现位深也不对。

DSD 分支刻意不报「带宽百分比」：DSD 的 Nyquist 是 352.5/705.2 kHz，
按 PCM 的口径算出来永远接近 100%，这个数字对 DSD 毫无意义，
DSD 要看的是内容边界与噪声整形斜率。'''

auth['_ultrasonic_bands.band'] = '''取某个频段内的中值电平（相对频谱峰值），无数据时返回 -200 dB。

用中值而不是均值：超声段常有单根窄带干扰（开关电源的固定频点），
均值会被它整体抬高，中值对这种离群点免疫。

``-200.0`` 作为「无数据」哨兵而不是 0：频谱是相对峰值的 dB 值，
0 表示「和峰值一样响」，用它当缺失值会让判据误以为超声段能量极高。'''

auth['_detrended_correlation.detrend'] = '''去掉宏观趋势，只保留峰谷起伏（中值滤波估计包络后相减）。

窗口约 500 Hz：太窄会把真实的频谱峰当成趋势抹掉，太宽则去不干净
「随频率衰减」的宏观斜率 —— 而正是这个斜率让不相关的两段也长得像。

``mode="edge"`` 填充：频谱两端没有邻居，用零填充会在边界造出一个
巨大的假峰，把相关系数拉低。'''

SPEC[A] = auth


def main() -> None:
    out = Path('tools/docs_batch3.json')
    out.write_text(json.dumps(SPEC, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'写入 {out}：' + '，'.join(f'{k} {len(v)}' for k, v in SPEC.items()))


if __name__ == '__main__':
    main()
