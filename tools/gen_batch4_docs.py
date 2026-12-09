"""生成 player/decoder.py、player/signal_path.py、ui/glyphs.py 的 docstring 规格。"""

from __future__ import annotations

import json
from pathlib import Path

SPEC: dict[str, dict[str, str]] = {}

# ---------------------------------------------------------------- player/decoder.py
D = 'src/seqaudio/player/decoder.py'
d: dict[str, str] = {}

d['DecodeSpec.start_sec'] = '''播放起点（秒），由 ``start_ms`` 换算并夹到非负。

CUE 分轨的起点来自索引表，脏 CUE 里出现过负偏移，这里夹一次比在每个
调用点判断更省心 —— 负起点会让 ``drag`` 到越界位置，ffmpeg 直接不开流。'''

d['FFmpegDecoder.__init__'] = '''准备解码器（此时**不**启动 ffmpeg 进程）。

``ring`` 可为 ``None``：测试与「只解码不播放」的路径不需要环形缓冲，
此时 ``read_block`` 由调用方自己驱动。

``on_error`` / ``on_eof`` 会在解码线程里被调用，实现方不得碰 Qt 控件 ——
这条约束写在类文档里，这里再没有强制手段，只能靠注释反复提醒。'''

d['FFmpegDecoder.frames_pushed'] = '''累计已写入环形缓冲的帧数（含被丢弃的部分，见 ``dropped_frames``）。

用它算播放位置而不是读环里的可读量：缓冲区有几十毫秒的存量，
按可读量算出来的位置会一直落后于实际听到的声音。'''

d['FFmpegDecoder.at_eof'] = '''ffmpeg 是否已经结束（正常读完或出错退出都算）。

用 ``Event`` 而不是布尔量：这个标记要在解码线程里写、在 UI 线程里读，
``threading.Event`` 自带内存屏障，裸 bool 在多核上可能读到旧值。'''

d['FFmpegDecoder.resume_feeding'] = '''恢复向环形缓冲喂数据（继续播放时用）。

只 ``Event.set()`` 不阻塞等待：本方法是 UI 线程调的，等线程真正开始
喂数据会把界面卡住几十毫秒，而这个等待对正确性毫无帮助 —— 环里还有存量，
用户按下继续到听到声音之间本来就允许有缓冲延迟。'''

d['FFmpegDecoder._report_error'] = '''统一错误出口：先记日志，再回调宿主（如果有）。

``except BaseException`` 而不是 ``Exception``：回调实现里一个笔误
（例如 ``SystemExit`` 或断言）会让解码线程静默死掉，而静默死掉的后果是
整场播放没有声音、也没有任何提示。宁可吞掉并记日志，也不能让线程终止。'''

d['_InfoLike.__init__'] = '''构造一个只带「位深/采样率/声道/DSD」四个属性的轻量替身。

``__slots__`` 而非普通类：这个对象在每次开流时都会新建，
``_pick_sample_fmt`` 之类的函数只读几个属性，用 slots 能省掉一份 ``__dict__``。'''

SPEC[D] = d

# ---------------------------------------------------------------- player/signal_path.py
S = 'src/seqaudio/player/signal_path.py'
s: dict[str, str] = {}

s['SignalStage.__post_init__'] = '''补齐 label、把 status 规整成枚举、并对 detail 做违禁词改写。

``status`` 允许传字符串：信号路径的数据可能来自 JSON（探测缓存、诊断快照），
反序列化后是字符串，这里统一转一次枚举，否则下游 ``status.value`` 会炸。

``assert_wording`` 是合规硬约束：信号路径的文案里不允许出现「比特完美」
「无损传输」这类可被解读为音质承诺的说法，违规表述在这里被统一改写。'''

s['SignalStage.i18n_key'] = '''这一级在翻译表里的键（未登记的级回落到 ``sig_stage_<key>``）。

回落规则写在这里而不是在各语言表里补齐：新增一级时忘了加翻译，
界面会显示键名而不是崩溃，且一眼能看出漏了什么。'''

s['SignalStage.to_dict'] = '''序列化成可 JSON 化的字典（含 ``i18n_key`` 供界面二次翻译）。

同时给 ``label``（当前语言已翻译的文本）和 ``i18n_key``：诊断快照存的是
键，界面渲染时按当前语言再翻一次；直接存译文的话，用户切语言后
旧快照里的文字不会跟着变。'''

s['Counters.to_dict'] = '''计数器快照（数值型，界面直接绑定）。

``gain_db`` 与 ``last_gap_ms`` 保留两位小数：浮点原值会出现
``-0.0000000001`` 这种显示，用户读不出有用信息。

所有字段都套 ``int(...)`` / ``float(...)``：这些计数器在回调线程里自增，
读的瞬间可能拿到 numpy 标量，不转成原生类型会让 JSON 序列化失败。'''

s['SignalPath.__init__'] = '''构造信号路径（默认 9 级描述）。

``counters or Counters()`` 而不是默认参数直接写 ``Counters()``：
dataclass 实例作为默认参数会被所有调用方共享，一处的欠载计数会
「传染」到所有路径。'''

s['SignalPath.stage'] = '''按 key 取某一级；不存在时返回 ``None``。

线性扫 9 个元素比起建索引更快也更简单，这个函数在每帧刷新里都会被调，
但 9 次字符串比较的开销完全可以忽略。'''

s['SignalPath.to_dict'] = '''完整快照：9 级 + 计数器 + 摘要 + 是否可声称无软件改动。

``no_software_change`` 是给「关于/诊断」页用的合规字段：只有在整数通路、
音量旁路、无 DSP、无重采样同时成立时才为真，界面上据此决定是否显示
「输出未经软件修改」这类表述（见 ``is_bitperfect_claimable``）。'''

s['SignalPath.__repr__'] = '''调试用单行表示（只打摘要，不打 9 级明细）。

明细会让日志一行变成几十行，出问题时反而更难扫。'''

SPEC[S] = s

# ---------------------------------------------------------------- ui/glyphs.py
G = 'src/seqaudio/ui/glyphs.py'
g: dict[str, str] = {}

g['draw_glyph.tri'] = '''在 ``rect`` 内按归一化坐标画一个实心三角（0~1 的相对位置）。

坐标写成相对值而不是像素：图标要在 16px 到 40px 的按钮上通用，
绝对值在缩放后会变形。

画完立刻把 brush 复位成 ``NoBrush``：``tri`` 是内嵌回调，后面还要继续
描边画其他元素，带着实心 brush 会把后续的线全变成粗块。'''

g['GlyphButton.__init__'] = '''构造一个自绘矢量图标按钮。

``setFlat(True)`` + 只留下 ``text`` 供无障碍使用：QSS 的按钮背景与自绘
圆角会打架（QSS 的 border-radius 不裁顶层窗口，也不裁自绘内容），
所以外观全部交给 ``paintEvent``，Qt 的按钮样式只保留点击语义。

``WA_Hover`` 必须显式打开：自绘按钮默认收不到 ``enterEvent``/``leaveEvent``，
不设这个属性的话悬停高亮永远不会出现。

尺寸用 ``setFixedSize``：图标按钮在工具栏里必须严格等高，按 sizeHint
自适应会让同一行的按钮高矮不齐。'''

g['GlyphButton.is_emphasized'] = '''是否处于「强调」状态（正在播放的按钮用它做视觉反馈）。'''

g['GlyphButton.sizeHint'] = '''固定尺寸即尺寸提示：图标按钮不该被布局拉伸。'''

g['GlyphButton.enterEvent'] = '''悬停进入：置位并重绘。

``WA_Hover`` 只保证事件能送到，不会自动触发重绘 —— 自绘控件必须自己
``update()``，这是自绘按钮最常见的「悬停没反应」原因。'''

g['GlyphButton.leaveEvent'] = '''悬停离开：清位并重绘（同上，必须手动 update）。'''

g['GlyphButton.changeEvent'] = '''状态变化（可用性/焦点/父窗口启用态）时重绘。

启用态改变会改变图标与背景配色，但这些变化不会自动触发 ``paintEvent``；
不在这里补一次 ``update()``，禁用后按钮会保持上一个配色直到别的原因重绘。

``super().changeEvent(event)`` 必须先调：基类要处理 ``StyleChange``
等事件，漏掉会让按钮在换主题后不刷新。'''

g['GlyphButton.paintEvent'] = '''自绘按钮：铺底（玻璃/强调）+ 画图标。

``side`` 取宽高较小值并按它算矩形：按钮被布局拉成非正方形时，
按 side 画能保证图标仍是正圆/正三角而不是被拉伸变形。

强调态与玻璃态走两套 ``_paint_*_body``：强调态是实心主色底，
玻璃态是半透明 + 细描边，两者的按下/悬停明度变化规律不同，
合在一个函数里只会变成一堆 if。'''

SPEC[G] = g


def main() -> None:
    out = Path('tools/docs_batch4.json')
    out.write_text(json.dumps(SPEC, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'写入 {out}：' + '，'.join(f'{k} {len(v)}' for k, v in SPEC.items()))


if __name__ == '__main__':
    main()
