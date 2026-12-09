"""生成 core/probe.py、core/report.py、pipeline/cue_split.py、pipeline/matcher.py、ui/delegate.py、ui/spectrum.py 的 docstring。"""

from __future__ import annotations

import json
from pathlib import Path

SPEC: dict[str, dict[str, str]] = {}

# ---------------------------------------------------------------- core/probe.py
PR = 'src/seqaudio/core/probe.py'
p: dict[str, str] = {}

p['_format_name'] = '''把扩展名/格式码映射成用户看得懂的格式名（FLAC / MP3 / M4A …）。

映射表按扩展名而不是 mutagen 的类型名：用户认的是文件名后缀，
``mutagen.flac.FLAC`` 这种类名不该出现在界面上。

未登记的扩展名回退成大写缩写：宁可显示 ``XYZ`` 也不要显示空串，
空串会让格式列看起来像"没读到"而不是"不认识的格式"。'''

p['_safe_size'] = '''读文件大小，失败返回 0（不抛）。

探测阶段文件变动是常态（用户同时在整理目录），一个消失的文件不该
让整批扫描中断；0 表示「未知」，在报表里就是空白而不是错误。'''

p['_safe_int'] = '''宽松地把标签值转成整数；``None`` 或不可转时返回 ``None``。

返回 ``None`` 而不是 0：``track`` / ``disc`` 字段的「没有值」与「值是 0」
在语义上完全不同 —— 0 会让排序把无编号曲目排到最前。'''

p['_safe_float'] = '''宽松地把标签值转成浮点；不可转时返回 ``None``。

标签里的时长/增益可能写成 ``"3:45"`` 这种格式，转不了就应当当作没有，
而不是猜一个数字写进显示。'''

p['_codec_is_lossless'] = '''按 ffmpeg 的 codec 名判断是不是无损编码。

``pcm_*`` 要单独排除 mu-law / a-law：它们虽然也是 ``pcm_`` 前缀，
但都是有损对数压缩（电话音质），算进无损会让「只看无损」筛出一堆
8bit 的录音。

``dsd_*`` 一律算无损，与现代播放器与用户直觉一致（见判定模块的口径）。'''

p['_has_cjk'] = '''字符串是否含中日韩统一表意文字。

用于决定繁简统一、以及「中文名要不要去掉 artist 限定重查」这类分支，
不能用 ``isalpha()``（对中文也返回真）。'''

SPEC[PR] = p

# ---------------------------------------------------------------- core/report.py
RP = 'src/seqaudio/core/report.py'
r: dict[str, str] = {}

r['_row'] = '''把一首曲目摊平成「列键 → 文本」的字典（CSV 一行的原始数据）。

``notes`` 用 ``" | "`` 拼接：多行备注直接拼进去会让 CSV 里出现裸换行，
Excel 打开时行数错乱。'''

r['export_csv'] = '''导出 CSV 报表，返回实际写入的路径。

``encoding="utf-8-sig"``：带 BOM 的 UTF-8 是 Excel 双击打开中文不乱码的
唯一可靠方式（``utf-8`` 在简体中文 Windows 上会被按 GBK 解码）。

``newline=""`` 交给 csv 模块自己管换行：不加会在 Windows 上产出空行。'''

r['default_report_name'] = '''默认报表文件名（前缀 + 到秒的时间戳）。

精确到秒：同一批处理里可能连续导出两次，同名会静默覆盖上一份。'''

r['summarize'] = '''按状态统计曲目数量（``{状态文本: 数量}``）。

键用状态的显示文本而不是枚举名：这些数字直接喂给状态栏与统计卡，
省掉一层映射；代价是改了状态文案就要同步改读取方，因此状态文本视为稳定契约。'''

r['RunSummary.of'] = '''从曲目列表汇总一次运行的统计（按状态计数）。

``elapsed`` 由调用方传入而不是在这里掐表：耗时要覆盖整个批处理
（含准备与收尾），在这里取时间只能量到汇总这一瞬间。'''

r['RunSummary.text'] = '''一行可读的汇总文案（共 N 首：完成/失败/待确认/跳过/不支持）。

顺序按「用户关心的优先级」排列，完成在最前；「不支持」放最后，
它是预期情况而不是错误。'''

SPEC[RP] = r

# ---------------------------------------------------------------- pipeline/cue_split.py
CS = 'src/seqaudio/pipeline/cue_split.py'
c: dict[str, str] = {}

c['SplitSummary.text'] = '''分轨导出的汇总文案（成功/总数、带歌词、失败）。

``created/total`` 用分数形式而不是两个独立数字：用户一眼就能看出
「12 轨里出了 3 个」这种部分失败，比读两个数字再自己减更快。'''

c['format_suffix'] = '''格式码 → 输出文件后缀（``.flac`` / ``.wav``）。'''

c['format_label'] = '''格式码 → 界面上显示的格式名（含体积说明）。'''

c['_find_ffmpeg'] = '''取 ffmpeg 路径；导入失败或找不到时返回 ``None``。

包 ``except Exception`` 是因为 ``core.authenticity`` 在导入时会连带
尝试加载 imageio_ffmpeg，缺包时抛的是 ``ImportError`` 而非业务异常 ——
分轨模块不该因此整块不可用，找不到就由上层给出「缺解码组件」的提示。'''

c['_safe_filename'] = '''按「序号 - 歌名.后缀」生成安全的输出文件名。

``\\\\/:*?"<>|`` 这九个字符在 Windows 上是非法字符，不替换会直接
``OSError``；用下划线替换而不是删除，能保住字符位置、避免两个不同
歌名撞成同一个文件名。

歌名为空时回退 ``Track NN``：CUE 里没有 TITLE 行很常见，
空名字会让所有轨都变成 ``01 - .flac`` 这样互相覆盖。'''

c['_dsf_duration'] = '''读 DSF/DFF 文件的时长（失败返回 0）。

``with_cue=False``：这里只需要这个文件本身的时长，带 CUE 探测会去
找同目录的 CUE 并展开，白白多做一轮 IO 还可能拿到分轨时长。
包 ``except`` 是因为刚写出的 DSF 可能还没被刷到磁盘，探测会失败。'''

SPEC[CS] = c

# ---------------------------------------------------------------- pipeline/matcher.py
MT = 'src/seqaudio/pipeline/matcher.py'
mm: dict[str, str] = {}

mm['duration_score'] = '''按时长差给 0~1 的相似度分（无信息时给 0.5 中性分）。

分档而不是线性衰减：时长标签本身就是整秒精度，差 1~2 秒完全可能是
「前奏静音算不算」的口径差异，线性打分会把这种正常差异当成不匹配。

未知时长给 0.5 而不是 0：没有信息时不该惩罚候选，否则缺时长的文件
永远匹配不上（很多本地文件确实没写时长）。'''

mm['Matcher.__init__'] = '''构造匹配器：注入 HTTP 客户端 + 各源开关 + 权重与阈值。

各源开关逐个具名传参而不是塞一个配置对象：调用方（pipeline.processor）
只关心「这一批启用了哪些源」，传 settings 会让 matcher 反向依赖 core.config。

``weights or ScoreWeights()``：默认权重在类里集中定义，
调用方只在测试里需要覆盖它。'''

mm['Matcher.query'] = '''多源接力检索元数据（网易云 → QQ → MusicBrainz → iTunes）。

接力而非并集：并集要等最慢的源返回，接力能在第一个像样的结果处就停，
在几百首的批量匹配里这个差别是分钟级的。

``duration`` 必须传下去：聚合层用它救回改过名的版本（时长几乎一致
但标题不同），也用它挡掉明显无关的结果。'''

mm['Matcher.score'] = '''给一个候选打 0~1 的综合分（标题/歌手/专辑/时长/源分数加权）。

``s_artist`` / ``s_album`` 缺失时给 0.6 中性分而不是 0：大量本地文件
没有歌手或专辑标签，给 0 会让这些曲目永远低于阈值、全部转「待确认」。

目录推断的专辑（``album_hint``）单独加减分而不是调大 album 权重：
它是很强的先验（整批同属一张专辑），但权重一调大就会让「专辑名相似
但其实是别的唱片」也被拉上来。分别给 +0.14 / +0.05 / -0.06 三档，
命中加分、模糊小加、明确冲突减分。

末尾 ``max(0.0, min(1.0, total))``：版本惩罚可能把分数压到负数，
超出 [0,1] 的置信度会污染下游的阈值判断与百分比显示。'''

mm['Matcher.rank'] = '''给全部候选打分并按置信度降序返回（就地写入 ``candidate.confidence``）。

就地写而不是返回新对象：下游的候选对话框与「一键确认」都直接读
``candidate.confidence`` 做显示与排序，另存一份映射需要处处同步。'''

mm['Matcher.match'] = '''主流程：检索 → 打分排序 → 组装 ``MatchResult``（按需补歌词）。

检索条件里的专辑只取「文件自带标签」的那份，不用目录推断的
``album_hint``：把它当检索条件会把其他发行版直接滤掉，反而可能
一首候选都搜不到（打分的先验与检索的过滤是两件事）。'''

SPEC[MT] = mm

# ---------------------------------------------------------------- ui/delegate.py
DG = 'src/seqaudio/ui/delegate.py'
g: dict[str, str] = {}

g['_mono_font'] = '''等宽字体（规格/时长/位深这类数字列用，避免字符宽度跳动）。

``setFamilies`` 给一串回退：Cascadia Mono 只在 Win10 1809+ 自带，
缺了要能落到 Consolas 而不是让 Qt 随便挑一个衬线字体（数字会看起来歪）。'''

g['_paint_status_pill'] = '''画状态胶囊（圆角小标签，底色由状态色低透明度铺成）。

``opt.text = ""`` 之前的 ``drawControl`` 只画背景，文字由这里自己画：
QSS 无法给单元格文字加"胶囊底"，只能自绘。

胶囊宽度夹到 ``rect.width() - 4``：状态文字偶尔会变长（本地化后德语尤其长），
不夹会画出单元格边界、压到相邻列。

播放行左移 24px 让出 ▶ 图标的位置：不挪的话播放指示与状态胶囊重叠。'''

g['_paint_text'] = '''按列语义画单元格文字（等宽列、置信度配色、判定配色、省略号）。

判定列先取色再翻译文本：``VERDICT_COLORS`` 的键是判定结论的中文原文，
翻译后的文本再也查不到颜色 —— 顺序反了会导致判定列全变成灰色。

``elidedText`` 用 ``ElideRight``：路径与歌名都是「前半段有辨识度」，
从右边截断比从中间截断更容易看出是哪首。

加粗只给歌名列：整行加粗等于没有重点。'''

g['_confidence_color'] = '''置信度文字 → 颜色（绿 / 黄 / 红三档）。

阈值 0.8 与 0.62 分别对应「可直接采纳」与 pipeline 的默认匹配阈值：
两者必须同源，否则会出现「显示红色但已经被自动写入了」的矛盾。'''

g['sizeHint'] = '''行高下限 32px（触控与高 DPI 下 24px 会显得挤）。

``max`` 而不是硬写 32：用户把字号调到 125% 时，基类算出的高度会超过 32，
硬写会把文字截掉一半。'''

SPEC[DG] = g

# ---------------------------------------------------------------- ui/spectrum.py
SP = 'src/seqaudio/ui/spectrum.py'
s: dict[str, str] = {}

s['SpectrumView.reset_view'] = '''重置缩放：视口恢复成完整的时间 × 频率范围并重绘。

``self._db is None`` 时直接返回：还没加载数据就重建会画出空坐标轴，
用户会以为「这个文件没有频谱」。'''

s['_AnalyzeWorker.__init__'] = '''记录要分析的曲目（线程启动时不再碰 UI 状态）。

只存 Track 引用不拷贝字段：分析要读 path 与 info 两个来源，
拷字段容易在两者之间漏掉一个。'''

SPEC[SP] = s


def main() -> None:
    out = Path('tools/docs_batch6.json')
    out.write_text(json.dumps(SPEC, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'写入 {out}：' + '，'.join(f'{k} {len(v)}' for k, v in SPEC.items()))


if __name__ == '__main__':
    main()
