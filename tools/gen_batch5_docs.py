"""生成 core/model.py、core/paths.py、ui/i18n.py、ui/health.py、ui/player_signals.py 的 docstring 规格。"""

from __future__ import annotations

import json
from pathlib import Path

SPEC: dict[str, dict[str, str]] = {}

# ---------------------------------------------------------------- core/model.py
MD = 'src/seqaudio/core/model.py'
m: dict[str, str] = {}

m['Track.name'] = '''文件名（含扩展名）：列表里「文件名」列的显示源，也用于日志。

取 ``path.name`` 而不是把路径存一遍：CUE 分轨与整轨共享同一个 path，
各存一份副本只会让重命名后出现不同步。'''

m['Track.title'] = '''显示用歌名：working → original → 文件名主干，三级回退。

必须回退到文件名：很多抓轨文件一个标签都没有，列表里整片空白用户
根本没法判断哪首是哪首。三级顺序也说明「用户的编辑（working）优先于
文件里的原始值（original）」。'''

m['Track.artist'] = '''显示用歌手：working 优先于 original，都没有时为空串。

不回退到文件名：文件名里的歌手常带分隔符与专辑前缀，猜错了比空着更误导。'''

m['Track.album'] = '''显示用专辑：working 优先于 original。'''

m['Track.exists'] = '''文件当前是否还在磁盘上（捕获 OSError）。

包 try 是因为 Windows 上路径过长或盘符被卸载时 ``exists()`` 本身会抛
``OSError``，而所有调用方（清理、去重、导出）都把它当纯判断用，
让它抛出去会把整批处理打断。'''

m['Track.note'] = '''追加一条处理备注（去重，保持首次出现的顺序）。

去重是必要的：同一首歌可能被「去水印」「去序号」「自动对齐」各记一次，
重复的相同文字会把详情面板刷满，用户看不到真正不同的那几条。'''

m['Track.to_dict'] = '''导出为可 JSON 化的字典（报表、诊断快照、测试断言共用）。

``confidence`` 保留三位小数：匹配分数是浮点，原值会写出
``0.8749999999999999`` 这种噪声，报表里读不出信息。

只导出 ``working`` 标签而不带 ``original``：报表描述的是「处理后的结果」，
两个都带会让 CSV 宽度翻倍且没人分得清该看哪一列。'''

SPEC[MD] = m

# ---------------------------------------------------------------- core/paths.py
P = 'src/seqaudio/core/paths.py'
p: dict[str, str] = {}

p['_writable'] = '''探测目录是否真的可写（建目录 + 写一个探针文件 + 删除）。

只看权限位不够：Windows 上「Program Files」下的目录即便 ACL 允许，
也会被 UAC 虚拟化重定向到 VirtualStore，写进去的文件在程序看来"存在"
但用户在原路径找不到。实际写一次是最可靠的判断。

探针文件名带 PID：多实例同时启动时不会互相踩掉对方的探针。'''

p['_kept_data_dir'] = '''安装版/不可写环境下的数据目录（%APPDATA%\\SeqAudioManager）。

``APPDATA`` 取不到时退回 ``LOCALAPPDATA``，两者都没有才用临时目录：
临时目录会被系统清理，配置丢在这里等于每次重启都重置，
所以它是最后手段而不是首选。'''

p['config_path'] = '''主配置文件路径（``data_dir()/config.json``）。'''

p['presets_path'] = '''参数预设文件路径（与 config.json 同目录，便于整体搬迁）。'''

p['cache_dir'] = '''HTTP 磁盘缓存目录（存在则复用，不存在则创建）。

每次调用都 ``mkdir(exist_ok=True)``：缓存目录可能被用户的清理工具删掉，
缓存写入方不该每次都自己判断一遍。'''

p['log_dir'] = '''日志目录（同上，随取随建）。

放在 ``data_dir()`` 下而不是系统临时目录：日志是排障的唯一凭据，
必须跨重启保留。'''

p['default_backup_dir'] = '''默认的写盘备份目录；用户可在设置里改成别的盘。

不主动创建：备份目录可能指向一个当前不存在的移动硬盘，
在这里 mkdir 会直接失败并让设置面板报错，真正的创建交给写入前那一刻。'''

SPEC[P] = p

# ---------------------------------------------------------------- ui/i18n.py
I = 'src/seqaudio/ui/i18n.py'
i: dict[str, str] = {}

i['set_locale'] = '''切换当前语言；非法语言码静默忽略。

不抛异常也不回落：调用方（菜单、设置、命令行）各自可能传入未知值，
静默保留上一个有效语言比让启动流程崩掉更合适。'''

i['current'] = '''当前语言码（如 ``zh_CN`` / ``en``）。'''

i['locale_names'] = '''语言码 → 显示名的副本。

返回副本而不是原字典：调用方（菜单构建）会遍历它，直接给内部字典
会让外部无意间的修改污染全局语言表。'''

i['tr_theme'] = '''主题名 → 当前语言译文（键形如 ``theme:dark``）。

主题名是英文标识（dark / light / glass…），翻译表里用前缀区分，
避免与普通词条重名。'''

i['_match_template'] = '''把一段文本匹配到「中文模板 → 译文」的索引项。

先按首字符查桶、再查 ``None`` 桶：绝大多数文案首字符不同，按首字符
分桶能把几百条模板的线性扫描降到几次比较；``None`` 桶放那些无法确定
首字符的模板（以变量开头），作兜底。

返回 ``(源模板, 命名组)``：命名组用于把模板里的变量原样替换回译文。'''

i['localize_tree.apply_text'] = '''读取控件文本、翻译、有变化才写回。

``except (AttributeError, RuntimeError)``：控件可能已经在 ``deleteLater``
之后被销毁，此时 setter 抛 ``RuntimeError``（"wrapped C/C++ object has
been deleted"）。翻译是尽力而为的遍历，不能因为一个死控件中断整棵树。'''

i['i18n.eventFilter'] = '''自动翻译新弹出的窗口（Show 事件时做一次语言本地化）。

靠这个过滤器而不是在每个对话框里手写 ``localize_tree``：新增对话框时
很容易忘记加那行调用，而漏掉的后果是「主界面英文、弹窗中文」的混排。

只处理 ``isWindow()`` 的顶层控件：子控件会在父窗口本地化时被一起处理，
重复遍历纯属浪费。'''

SPEC[I] = i

# ---------------------------------------------------------------- ui/health.py
HD = 'src/seqaudio/ui/health.py'
h: dict[str, str] = {}

h['HealthDialog.__init__'] = '''曲库体检对话框：汇总卡 + 重复文件表 + 问题清单表 + 导出。

构造末尾直接 ``refresh()`` 而不等用户点按钮：打开这个窗口的人目的就是
「看结果」，多一次点击没有任何意义。

``setMinimumSize(820, 560)``：两张表都有 5 列且最后一列是完整路径，
再窄就只能看到一串省略号。'''

h['HealthDialog._make_table'] = '''按统一规格造一张只读结果表。

``setStretchLastSection(True)``：两张表的最后一列都是「说明/路径」这种
长度不定且最需要看的字段，让它吃掉剩余宽度比留白更合理。

``NoEditTriggers`` + ``SelectRows``：这是报表而不是编辑器，
但整行选中要保留 —— 用户需要复制路径去手动处理。'''

h['HealthDialog.refresh'] = '''重新跑一遍体检并填表。

``setOverrideCursor(WaitCursor)`` 包在 ``try/finally`` 里：
``analyze_library`` 要读文件哈希，几千首时会有可感知的停顿，
没有等待光标用户会连点几次「重新扫描」。'''

h['HealthDialog._fill_summary'] = '''重建顶部汇总卡（先清空再按统计项铺）。

``deleteLater`` 而不是 ``setParent(None)``：旧卡片还挂在布局里时直接
丢引用会留下悬空 widget，``deleteLater`` 交给事件循环安全回收。

按 ``index // 5`` / ``index % 5`` 排成五列网格：统计项有十来个，
单行排列会挤出窗口宽度。'''

h['HealthDialog._fill_duplicates'] = '''填「重复文件」表，用颜色区分完全重复与疑似重复。

「完全相同」（哈希一致）标红、「疑似同一首歌」标黄：前者可以放心删，
后者需要人工听一遍，两者的处理决心完全不同，不能一视同仁。

``wasted_bytes`` 为 0 时显示 ``—``：疑似重复组不产生"多余体积"这个量，
显示 0 会让人误以为「有重复但不占空间」。'''

h['HealthDialog._fill_issues'] = '''填「问题清单」表（每行一首曲目的一个问题）。

说明列超宽时截到 420px：这一列的内容可以很长（多个 reasons 拼接），
不夹一下会把整张表撑到需要横向滚动，其他列全看不见。'''

h['HealthDialog._export'] = '''导出体检报告为 CSV（用户选路径，失败弹提示）。'''

SPEC[HD] = h

# ---------------------------------------------------------------- ui/player_signals.py
PS = 'src/seqaudio/ui/player_signals.py'
s: dict[str, str] = {}

s['_SignalRow.__init__'] = '''构建一行：级名（加粗、固定最小宽）+ 状态徽标 + 说明文字。

``setMinimumWidth(64)`` 给级名：九级的名字长度不一（「重采样」「音量」
「输出」），不留最小宽度的话每行徽标会左右错位，看起来像没对齐的表格。

说明文字用 ``objectName=hint`` 走 QSS 弱色，与徽标形成主次。'''

s['PlayerSignalsPanel.__init__'] = '''构建信号路径面板（九级行 + 计数器行 + 总述）。

``FALLBACK_STAGE_KEYS`` 兜底：面板在引擎还没配置过信号路径时就要能显示，
用一组静态的级名建行，等第一次快照来了再按真实 key 校正。'''

s['PlayerSignalsPanel.row_count'] = '''当前面板里的级数（正常为 9）。'''

s['PlayerSignalsPanel.row_detail'] = '''某一级的说明文字（测试与手工核对用）。'''

s['PlayerSignalsPanel.summary_text'] = '''面板顶部的总述文字。'''

s['PlayerSignalsPanel.counter_text'] = '''某个计数器当前的显示值（如 ``underruns``）。'''

s['PlayerSignalsPanel._update_counters'] = '''刷新底部计数器小字（欠载 / 丢帧 / 重采样次数）。

每个值都 ``int()`` 并吞 ``TypeError``：计数器来自引擎快照，可能因为
刚开流而缺字段，也可能被 JSON 往返变成字符串。一个字段坏掉不该让
整行数字停在上一次的旧值。

采样率单独从 ``snapshot["rate"]`` 取而不是读计数器：它不在
``Counters`` 里，属于信号路径的附属信息。'''

SPEC[PS] = s


def main() -> None:
    out = Path('tools/docs_batch5.json')
    out.write_text(json.dumps(SPEC, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'写入 {out}：' + '，'.join(f'{k} {len(v)}' for k, v in SPEC.items()))


if __name__ == '__main__':
    main()
