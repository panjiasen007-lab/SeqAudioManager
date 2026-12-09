"""生成 player_lyrics.py（11 处）docstring 的 JSON 规格。"""

from __future__ import annotations

import json
from pathlib import Path

M = 'src/seqaudio/ui/player_lyrics.py'
DOCS: dict[str, str] = {}


DOCS['_LyricsFetchWorker.__init__'] = '''记住联网匹配所需的元数据快照。

参数在构造时**全部拍平**成值传进来，不持有 track 对象引用：工作线程运行
期间用户可能换歌、甚至从列表移除这首歌，直接持有对象会在读属性时拿到
已经被改过的内容，抓到的是「上一首的歌名 + 这一首的时长」这种混合结果。

``channels`` 元组决定走哪几家曲库，默认三家的顺序是有优先级的：
网易云中文曲库最全，QQ 音乐补充，LRCLIB 是纯时间轴库作兜底。'''

DOCS['_LyricsFetchWorker.run'] = '''线程主体：按渠道抓歌词，结果通过信号回主线程。

``HttpClient`` 每次现建而不复用模块级实例：它的 ``concurrency``、
``offline`` 都取自当前 settings，用户可能在播放期间改了代理或切了离线，
复用会一直沿用旧配置。

三家源的开关是「settings 开关 AND 渠道选中」双重条件：右键点了「仅网易云」
但设置里把网易云关掉了，应当什么都不抓（尊重设置），而不是把它偷偷打开。

最外层 ``except Exception`` 统一转成 ``failed`` 信号：网络层的异常类型
五花八门（超时、JSON 解析、编码），漏一个就会让 worker 静默死掉，
界面上永远停在「正在联网匹配歌词…」。'''

DOCS['PlayerLyricsPanel.__init__'] = '''歌词面板：列表控件 + 空态提示 + 偏移标签，右键菜单挂两处。

``view`` 设成 ``NoSelection`` + ``NoFocus``：歌词是「跟随播放的展示」，
不该抢焦点也不该出现选中高亮 —— 用户按空格想暂停时，如果焦点在这个列表上，
空格会被它吃掉。

右键菜单同时挂在 ``view`` 和面板本体上：歌词区被列表铺满，但空态时列表
是空的、点上去命中的是面板背景，只挂一处会有一半区域点不出菜单。

``_offset_ms`` 从 settings 读、`set_track` 时不清：偏移是**全局偏好**
（用户的耳机/文件普遍有固定延迟），换歌不该重置。'''

DOCS['PlayerLyricsPanel.current_line_index'] = '''当前高亮行的下标；未开始或已停止时为 -1。

供外部（迷你条、状态栏）判断「有没有在跟唱」，不要用它去索引 ``_lines``。'''

DOCS['PlayerLyricsPanel.line_count'] = '''歌词行数（0 表示没有可显示的时间轴歌词）。'''

DOCS['PlayerLyricsPanel.offset_ms'] = '''当前歌词偏移的毫秒值（正数 = 歌词提前出现）。'''

DOCS['PlayerLyricsPanel._render'] = '''按 ``_lines`` 重建列表控件的内容。

``payload or "♪"``：LRC 里存在只有时间戳没有文字的行（间奏），
空字符串在 QListWidget 里会渲染成一条几乎不可见的高度，用户看起来像
「歌词漏了一段」；用一个音符占位能让段落留白看得见。'''

DOCS['PlayerLyricsPanel._refresh_offset_label'] = '''刷新偏移标签：0 显示「0.0 s」而不是「+0.0 s」。

零值带正号会让人以为「有一个加号在生效」，而不带符号的 0 更直观地表示
「没有偏移」。非零保留一位小数并带正负号，方向一眼可辨。'''

DOCS['PlayerLyricsPanel._show_context_menu'] = '''右键菜单：联网匹配（分渠道）+ 偏移微调 + 重置。

偏移项都返回新值而不是原地累加：``lambda s=step: ... self._offset_ms + s``
在 lambda 里读当前值，菜单展开后如果偏移被别处改了也能算对。

正负偏移各列一遍而不是用一个「+/-」切换：调歌词偏移是高频微调动作，
多一次点击就多一次中断。'''

DOCS['PlayerLyricsPanel._on_fetched'] = '''联网拿到歌词：先按 LRC 解析，解析不出时间轴就按纯文本铺开。

两条路径都要走：``set_lyrics`` 只处理带时间戳的 LRC，纯文本歌词
（很多平台返回的就是没有时间轴的文本）会被解析成空列表，
此时必须补 ``_render_plain``，否则界面显示「未找到歌词」却又收到了内容。

``hint_label`` 的可见性按 ``view.count()`` 判断而不是按 ``_lines``：
纯文本路径不写 ``_lines``，用它判断会把已有内容的界面重新盖上空态提示。'''

DOCS['PlayerLyricsPanel._on_fetch_failed'] = '''联网失败：只在标签里写原因，不弹窗。

自动匹配是「换歌就触发」的后台行为，弹窗会在连续切歌时糊满屏幕；
失败原因写进标签既有反馈又不打断。'''


def main() -> None:
    out = Path('tools/docs_lyrics.json')
    out.write_text(
        json.dumps({M: DOCS}, ensure_ascii=False, indent=2), encoding='utf-8'
    )
    print(f'写入 {out}，共 {len(DOCS)} 条')


if __name__ == '__main__':
    main()
