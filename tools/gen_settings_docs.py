"""生成 settings_panel.py（28 处）docstring 的 JSON 规格。"""

from __future__ import annotations

import json
from pathlib import Path

M = 'src/seqaudio/ui/settings_panel.py'
DOCS: dict[str, str] = {}


DOCS['SettingsPanel.__init__'] = '''构建右侧参数面板：五个页签 + 底部固定保存条。

页签按「用户思考顺序」而非代码模块划分：匹配 → 歌词 → 写入 → 外观 → 播放。
写盘相关的五张卡片（写入/水印/重命名/扫描/去重）挤在同一个页里，是因为它们
共享同一个心智动作「处理完要不要动文件」。

每个页签内套一层 ``QScrollArea`` 且 ``setWidgetResizable(True)``：面板宽度
可拖到 900px，卡片高度之和会超过窗口高度，不套滚动区在矮屏上会把底部保存条
挤到窗口外面 —— 保存条是**必须常在**的，所以它不进页签、直接挂在 root 布局。

``_sticky_notice`` 与 ``_auto_downgrading`` 是 E11 的两个状态位：严格模式被
自动降级时那条说明必须"粘住"，不能被后续能力摘要冲掉，详见
``_set_capability_hint``。

构造最后 ``load_from`` + ``_set_dirty(False)``：先把全部控件按 settings 填好，
再把脏标记清干净，否则载入过程每个 ``setChecked`` 都会把自己标成「未保存」。

``setMaximumWidth(900)`` 而不是 560：窗口最大化时右侧面板能真正吃到空间，
不留下一条空白（需求 5）。'''

DOCS['SettingsPanel._build_match_card'] = '''匹配与覆盖卡片：已有标签怎么处理、置信度阈值、CUE 补全。

阈值下限 0.30 而不是 0：阈值调到 0 等于「任何结果都自动写入」，
低分结果的破坏力远大于省下的手工时间，不给这个选项。

``setSingleStep(0.05)``：0.01 的步进要按十几次才动一格，实际没人这么用。'''

DOCS['SettingsPanel._build_source_card'] = '''联网数据源卡片：总开关 + 六个源 + 并发 / 超时 / 代理。

六个源之间是**优先级链**而不是平级开关：MusicBrainz 是元数据主源，
iTunes / 网易云 / QQ 音乐是兜底，LRCLIB / CAA 分别只管歌词与封面。
所以它们各自可关 —— 用户可能只信任其中一个源的元数据。

并发上限写死 8 而不是 32：这些公开接口都有速率限制，超过 8 并发基本等于
排队送 429，用户看到的只是「变慢了还老失败」。

代理留空表示用系统代理，不做任何探测：程序没有能力可靠判断系统代理是否
可用，猜错会让所有请求都走错通道。'''

DOCS['SettingsPanel._build_lyrics_card'] = '''歌词卡片：输出方式（外挂 / 内嵌 / 两者）+ 自动剔除广告。'''

DOCS['SettingsPanel._build_write_card'] = '''写入与备份卡片：写前备份、备份目录、ID3v2.3 兼容模式。

备份目录的「…」按钮只固定高度、宽度由最小宽度约束：不同主题的内边距不同，
写死 32px 宽会把省略号压没（只剩一个点，看着像坏控件）。

兼容模式默认关：ID3v2.3 + UTF-16 是给车载/老播放器用的，现代播放器读
ID3v2.4 + UTF-8 更好，无脑开启等于让所有人退化。'''

DOCS['SettingsPanel._build_watermark_card'] = '''水印清理卡片：广告后缀、曲目序号、歌名清洗、清空注释、简繁统一、屏蔽词。

「清空注释」的默认值与说明都写得比较重：注释字段里绝大多数内容是抓轨工具
塞的推广语，整段清空的收益远大于风险；但它同时会抹掉用户自己写的东西，
所以必须在 tooltip 里讲明白而不是只靠选项名。

``words_edit`` 固定 62px 高：多行文本框放进参数面板必须给固定高度，
否则它会按内容长度伸缩，整个页签的高度随之跳动。

卡片标题带 ``theme.WARN`` 色：这一页的开关都会真的改文件内容，
用警示色和其他「只是配置」的卡片区分开。'''

DOCS['SettingsPanel._build_rename_card'] = '''批量重命名卡片：总开关 + 模板 + 可用变量提示。

``placeholderText`` 用 ``DEFAULT_TEMPLATE`` 而不是把默认值填进输入框：
填进去的话用户分不清「这是我设的」还是「这是默认的」，留空即用默认更好。

变量提示行写死成 QLabel 而不是做成帮助弹窗：模板是最常改的一项，
变量表必须一眼可见，多一次点击就多一次猜错。'''

DOCS['SettingsPanel._build_scan_card'] = '''扫描与过滤卡片：递归、最短时长、分轨格式、预间隙处理。

最短时长上限 3600 秒：再长的单曲极少，给个无上限的 SpinBox 反而让
用户能一路滚到 99999。

分轨格式两项都带体积说明（约原盘 60% / 与原盘相近）：只写 FLAC/WAV
用户不知道差在哪，而这是要落盘占空间的选项。

预间隙选项默认「归入前一轨」：这是 EAC 与 CUE 的行业惯例，
按下一轨 INDEX 00 截止是更"学术"的做法，不适合当默认。'''

DOCS['SettingsPanel._build_appearance_card'] = '''字体与外观卡片：界面字体、数据字体、字号三档（实际四档）。

字体项在 userData 里存 ``choice.id``，显示文本拼了字体分类：用户不知道
「思源黑体」是黑体还是宋体，直接标出来省一次试错。

不含中文字形的字体在 tooltip 里**明说不含中文**并写明回退目标：不说的话
用户选了发现中文全变成另一种字体，会以为是 bug。

字号四档（90/100/110/125）而不是连续滑块：缩放值差 2% 根本看不出来，
离散档位反而好选也不会出现奇怪的中间值。'''

DOCS['SettingsPanel._appearance_values'] = '''读出（界面字体 id、数据字体 id、字号）三元组。

``currentData()`` 可能是 ``None``（下拉为空或还没载入），三个值各自
兜底到默认：任一缺失都不该让整个预览信号失败。

``float()`` 外面包 ``try``：userData 是手工放进 QVariant 的，
被外部代码改过之后可能是字符串，直接转会抛 ValueError 把预览打断。'''

DOCS['SettingsPanel._on_appearance_changed'] = '''字体/字号变化：发即时预览信号，同时标脏。

``_loading`` 守卫必须最先判断：``load_from`` 会逐个 ``setCurrentIndex``，
每次都会触发本槽，不拦住就会在载入时反复重配字体（肉眼可见的闪烁）。'''

DOCS['SettingsPanel._build_ui_card'] = '''界面与清理卡片：关闭行为、清理是否含疑似、是否生成文件夹封面。'''

DOCS['SettingsPanel._build_output_card'] = '''输出设备卡片：后端、设备、三档输出模式、回退策略、能力矩阵、DoP。

这是全项目最复杂的一张卡片，几个设计决定值得记下来：

**后端键写英文**（wasapi / directsound / mme / wdmks / asio）且与
``Settings.playback_output_backend`` 严格一致 —— 写中文或枚举名会在
存档/读档时对不上，表现为「重启后总是回到 MME」。

**ASIO 不在构建里时置灰而不是隐藏**：置灰 + tooltip 说明「当前构建不含
ASIO」，用户知道「有这个功能但没编进来」；隐藏会让人以为程序不支持 ASIO。

**三档模式用单选组而不是一个复选框**：独占有两档，严格档还要求整数通路
与 DSP 全旁路，「开了独占就能用」是两件事（见独占输出设计文档 §4.1）。

**``exclusive_check`` 是隐藏的布尔镜像**：v1.6 的调用方与测试都还在用
``setChecked(True)`` 表示选独占，留着它能避免一大片改动，但必须
``setVisible(False)``，否则面板上会出现两套互相打架的独占开关。

**能力矩阵默认 ``setVisible(False)``**：零出声探测要开流，代价不小，
只在用户真的选了独占档时才探一次。'''

DOCS['SettingsPanel._build_buffer_card'] = '''缓冲与解码卡片：缓冲时长、DSD→PCM 采样率、整数通路、DoP 直出。

缓冲下限 40 ms 与 ``core.config`` 的注释、引擎侧钳制值三处一致：
再深只是变钝，再浅必然欠载爆音。三个地方改动必须同步。

DSD→PCM 只给 88.2 / 176.4 / 352.8 kHz 三档：这些是 44.1k 家族的整数倍频，
DSD64 换过来不需要额外插值；给 48k 家族会让整条链路多一次重采样。

DoP 开关默认 ``setEnabled(False)``：直出能力取决于「载体率能不能真开出来」，
只有引擎侧探测才知道。一个"勾了没效果"的开关比没有开关更糟，
点亮由 ``set_dop_available(True)`` 负责。'''

DOCS['SettingsPanel._build_playback_card'] = '''播放行为卡片：恢复上次队列、播放时自动抓歌词。'''

DOCS['SettingsPanel._build_library_card'] = '''曲库卡片：启动自动载入、启用最近播放排序。'''

DOCS['SettingsPanel._current_backend_key'] = '''当前选中的输出后端键（缺省 mme）。

``mme`` 作为兜底而不是空串：空串会让引擎拿不到 hostapi 而退回它自己的
默认值，与面板上显示的后端不一致。'''

DOCS['SettingsPanel._on_backend_changed'] = '''切换输出后端：换设备表、重算模式约束与 DoP 能力。

设备表必须跟着换：同一台物理设备在每个 hostapi 下各占一条记录，
后端变了设备下拉里还是旧 hostapi 的条目，选中后引擎会拿别人的设备名去开流。
主窗口是设备的唯一持有者，这里只发键（``outputDeviceRefreshRequested``）。

ASIO 走单独分支：它不是「不支持独占」，而是天生只有独占一种语义，
所以隐藏三档单选框、换一行说明；而**非 WASAPI 退回共享**是另一回事 ——
WASAPI 之外的后端没有真正的独占实现，留着独占档只会让用户勾了却没效果。

``_loading`` 里只更新提示文本、不发信号：``load_from`` 期间重建信号会
让主窗口在面板还没填完时就去枚举设备，白白多做一遍。'''

DOCS['SettingsPanel.is_dirty'] = '''面板是否有未保存的修改（供关闭窗口时的确认框判断）。'''

DOCS['SettingsPanel._set_dirty'] = '''设置脏标记，并同步保存/还原按钮的可用状态与提示文字。

``save_btn`` 用内联 ``opacity:0.55`` 表示禁用态而不是 ``setEnabled(False)``
配合 QSS 伪状态：这个按钮的样式在不同主题下被反复覆盖，内联样式表现稳定。

两个按钮一起动：只亮「保存」不亮「还原」，用户改坏了想退回原值时
会发现还原按钮是灰的，只能关掉窗口重开。'''

DOCS['SettingsPanel._indent'] = '''把控件包一层带左内边距的容器，做出视觉缩进。

包容器而不是给控件设 ``setContentsMargins``：QCheckBox 这类控件的边距
只影响自身绘制，塞进表单布局后会被布局重新对齐，缩进看不出效果。'''

DOCS['SettingsPanel._dim_label'] = '''构造次要说明文字（统一 objectName=hint，由 QSS 上弱色）。'''

DOCS['SettingsPanel._notify'] = '''任意控件变化 → 标脏 + 广播 settingsChanged。

``_loading`` 守卫是这里最关键的：``load_from`` 会触发几十个
``toggled`` / ``currentIndexChanged``，不拦住的话一打开面板就整片标脏。'''

DOCS['SettingsPanel._pick_backup_dir'] = '''选择备份目录，选完立刻标脏。'''

DOCS['SettingsPanel.load_from'] = '''把 settings 的值灌进全部控件（只读方向，不写回）。

整个函数包在 ``_loading = True`` 里：这是唯一能压住几十个控件信号的手段，
退出时（``finally``）才恢复，中途抛异常也不会把面板永久卡在「载入中」。

枚举类字段一律 ``findData`` 后 ``max(0, index)``：``findData`` 找不到返回
``-1``，直接 ``setCurrentIndex(-1)`` 会把下拉框清空，用户看到的是空白项。

``online_check``（总开关）由 ``online_enabled and not offline_mode`` 合成：
两个字段在 Settings 里是分开存的（离线模式是运行时覆盖），
但界面上只有一个复选框，必须在这里做合成、在 ``apply_to`` 里做拆解。'''

DOCS['SettingsPanel.apply_to'] = '''把面板当前值写回 settings（不落盘），返回同一个 settings 对象。

``ConflictMode`` / ``LyricsMode`` 是 str 枚举，经 Qt userData 往返后会
退化成普通字符串，所以这里统一 ``str(...)`` 再赋值，不做 ``isinstance`` 判断。

``online_enabled`` 与 ``offline_mode`` 必须**同时**写：它们是一对镜像，
只写一个会出现「联网开着但离线模式也开着」，引擎侧读哪个字段决定行为，
两处不一致就是随机失败。

``rename_template`` 留空时回落到 ``DEFAULT_TEMPLATE``：空模板会让重命名
把所有文件改成空名（脚本层会拦，但拦下来等于功能不可用）。

``playback_strict_require_int`` 直接写 True 不读控件：严格独占按设计
**必须**走整数通路，这不是用户可选项（见独占输出设计文档 §4.1）。

``playback_device_probe_cache`` 每次保存都刷新：探测结果是有时效的
（换驱动、插拔设备后失效），存下来只是让下次启动少探一次，
不能当成永久真相。'''

DOCS['_WheelGuard.eventFilter'] = '''拦下滚轮事件并转成外层滚动条的滚动。

返回 ``True`` 表示事件已消费 —— 控件自身的滚轮行为因此不会发生。
这是「滚轮只滚面板」的实现要点：不是禁用控件的滚轮能力，而是把它
重定向，控件照常可以点开下拉、拖滑块、键盘步进。

``_scroll_area_for`` 返回 ``None`` 时**不消费**事件（``return False``）：
有些控件根本不在滚动区里（例如弹出后的下拉列表），此时应当让它
按默认行为处理，否则滚轮会彻底失灵。

一格滚轮按页高 1/8、最少 24 px：跟浏览器手感接近，也不会一格翻过整页。'''

DOCS['_WheelGuard._scroll_area_for'] = '''向上遍历父链，找到控件所属的 ``QScrollArea``。

沿父链找而不是在安装时就记住：参数面板的层级是动态搭出来的，
控件可能在安装过滤器之后才被 ``addWidget`` 进滚动区，此时父链还没接上。'''


def main() -> None:
    out = Path('tools/docs_settings.json')
    out.write_text(
        json.dumps({M: DOCS}, ensure_ascii=False, indent=2), encoding='utf-8'
    )
    print(f'写入 {out}，共 {len(DOCS)} 条')


if __name__ == '__main__':
    main()
