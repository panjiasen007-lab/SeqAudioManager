"""生成一批 core/app 层 docstring 的 JSON 规格（批 7）。"""

from __future__ import annotations

import json
from pathlib import Path

SPEC: dict[str, dict[str, str]] = {}


def add(path: str, mapping: dict[str, str]) -> None:
    SPEC.setdefault(path, {}).update(mapping)


# ------------------------------------------------------------------ app.py
AP = 'src/seqaudio/app.py'
add(AP, {
    'hook': '''未捕获异常的总出口：写日志 + 弹一次说明框。

闭包而非模块级函数，是为了能捕获到 ``app.py`` 里的 ``log`` 与导入进来的
``QMessageBox`` —— 这个钩子在最坏情况下运行（进程即将不可用），
任何新导入都可能再次失败。

``KeyboardInterrupt`` 直接交还默认钩子：Ctrl+C 是用户主动中断开发中的
进程，弹一个「程序遇到问题」的窗口只会挡住终端。

弹窗本身也包在 try 里：Qt 已经销毁时（退出过程中抛异常）``QMessageBox``
会再抛一次，那会把原始异常吞掉，日志里只剩一条无关的错。''',
    'create_app': '''创建（或复用）QApplication 并设好全局身份与样式。

复用已有实例：Qt 一个进程只允许一个 QApplication，测试与嵌入式调用
常常已经建好了。写 ``QApplication.instance() or QApplication(...)``
而不是无脑新建，才不会在测试里直接崩。

``setStyle("Fusion")`` 不能省：Windows 原生样式用自己的绘制逻辑，
会把 QSS 的圆角、配色、内边距全部覆盖掉，界面立刻退回系统默认长相。''',
})

# ------------------------------------------------------------------ core/cover.py
add('src/seqaudio/core/cover.py', {
    '_ext_for_mime': '''MIME → 文件后缀；未知 MIME 回退 ``.jpg``。

先按 ``;`` 切掉参数：封面接口常返回 ``image/jpeg; charset=binary``，
不去掉后缀部分就永远匹配不到映射表。

回退 ``.jpg`` 而不是抛错：绝大多数封面是 JPEG，猜错的代价只是文件名
后缀与实际字节不符，而播放器看图靠魔数、不靠后缀。''',
})

# ------------------------------------------------------------------ core/cue.py
add('src/seqaudio/core/cue.py', {
    '_unquote': '''去掉 CUE 字段两端的一对双引号（没有引号则原样返回）。

只剥一层且要求首尾都是引号：CUE 里出现过 ``FILE "a "b".wav" WAVE``
这种嵌套引号的文件名，无条件 ``strip('"')`` 会把内容也削掉。''',
    'parse_cue': '''解析 CUE 文本，返回 ``CueSheet``（含编码信息与警告列表）。

``read_bytes`` + ``decode_cue_bytes`` 而不是 ``read_text``：CUE 这个格式
几乎没有统一的编码，GBK / Shift-JIS / UTF-16 都真实存在，必须自己嗅探。

非 UTF-8 时往 ``warnings`` 里记一条而不是拒绝解析：转码后的内容大体正确，
用户需要的是「能导入 + 知道可能有个别乱码」，而不是一个打不开的文件。''',
})

# ------------------------------------------------------------------ core/integrity.py
add('src/seqaudio/core/integrity.py', {
    'CheckResult.text': '''单行结果文案：``[级别] 说明``，无说明时按 ok 显示「正常/异常」。''',
    'check_structure': '''检查文件结构完整性（FLAC 块、MP3 帧、WAV 头等）。

先做「文件不存在 / 空文件」两个廉价判断再进格式分支：空文件走
格式解析会得到「读取失败」这种含糊结论，直接说「空文件」用户才知道
该怎么处理。

FLAC 的 MD5 全零单独判为异常：全零意味着编码时跳过了 MD5 计算，
这类文件无法验证完整性，属于「看着正常但验不了」的隐形问题。''',
    'find_flac_cli': '''查找系统的 ``flac`` 命令行工具（用于深度校验），无则返回 ``None``。

只查 PATH 不查随包目录：官方 flac.exe 授权与体积都不适合随包分发，
深度校验是可选增强，缺了应当优雅降级。''',
})

# ------------------------------------------------------------------ core/logging_setup.py
add('src/seqaudio/core/logging_setup.py', {
    'QtLogHandler.emit': '''把一条日志转发给所有已注册监听器（界面日志视图）。

``record.getMessage()`` 单独包 try：格式化串与参数不匹配时它会抛异常，
而日志处理器自身抛异常会被 logging 打到 stderr、把真正的业务错误淹没。

遍历 ``list(_listeners)`` 的副本：监听器在回调里注销自己是常见写法，
直接遍历原列表会抛「列表在迭代中被修改」。

每个回调各自包 try：某个监听器（例如已被销毁的窗口）出问题，
不该让其余监听器漏掉这条日志。''',
    'add_listener': '''注册一个日志监听器（重复注册会被忽略）。

按「不在列表里才加」去重：界面重建时会重新注册，不去重会让同一条
日志在日志面板里出现两次。''',
    'remove_listener': '''注销日志监听器（不存在时静默返回）。

窗口关闭时必须调用：监听器持有窗口引用，不摘掉会让已关闭的窗口
一直被 Python 侧引用住，且下次有日志进来时往死控件写。''',
    'log_file_path': '''当天日志文件路径（按日期分文件）。

按天分文件而不是单一递增文件：排查「昨天那次崩溃」时，按日期找文件
比在几个 4MB 的分卷里翻要快得多。''',
    'setup_logging': '''初始化根日志器：文件（滚动）+ 控制台 + 界面监听器。

``_seqaudio_configured`` 幂等标记：这个函数会被 ``app.py`` 与测试
各调一次，重复加 handler 会让每条日志写两遍、文件体积翻倍。

文件 handler 包 ``try/except OSError``：只读目录、磁盘满、路径过长都会
在这里失败，而日志不可写不该让程序起不来 —— 退化到只有控制台输出。''',
})

# ------------------------------------------------------------------ core/lyrics.py
add('src/seqaudio/core/lyrics.py', {
    'count_timed_lines': '''统计带时间戳的歌词行数（用于判断是不是真的 LRC）。

用于区分「有时间轴可跟唱」与「纯文本歌词」：这个数字为 0 时界面
不做高亮跟随，避免整段文本被当成一行反复闪。

按行统计而非按时间戳个数：一行里可能有多个时间戳（同一句重复出现），
那仍然是「一行」。''',
    'sidecar_path': '''音频文件对应的同名 ``.lrc`` 路径（仅换后缀，不检查存在性）。

只换后缀不做 ``exists()``：读、写、删除三个场景都要用这个路径，
其中两个场景里文件本来就不存在。''',
    'write_sidecar': '''把歌词写成同名 ``.lrc`` 外挂文件，返回写入路径。

UTF-8 时写 ``utf-8-sig``（带 BOM）：Windows 上的老播放器与部分车载
设备认 BOM 才能正确识别 UTF-8，不带 BOM 会被当成本地编码显示成乱码。

非 UTF-8 时额外加一行 ``[ti:]``：GBK 等编码的 LRC 播放器通常要求
首行是标签行，直接以时间戳开头会被整段忽略。''',
})

# ------------------------------------------------------------------ core/rename.py
add('src/seqaudio/core/rename.py', {
    'RenamePlanItem.changed': '''这一项是否真的会产生改名（且计划本身可执行）。

``ok`` 与 ``old != new`` 缺一不可：不可执行项（目标已存在、路径非法）
就算新旧不同也不能算「待处理」，否则预览列表里会出现一批点不动的行。''',
    'RenamePlan.pending': '''待执行的重命名项（新旧路径确实不同）。''',
    'RenamePlan.blocked': '''被拦下的项（目标文件已存在、路径非法等）。''',
    '_field_value': '''按字段名取重命名模板要用的值（带合理的回退）。

``artist`` 回退到 ``albumartist``、``title`` 回退到文件名主干：
模板里写了 ``{歌名}`` 而文件没有标题标签时，回退到文件名远比留空好 ——
留空会生成 ``01 - .flac`` 这种互相覆盖的名字。

``track`` / ``disc`` 只取 ``/`` 前的一段：标签常写成 ``3/12``，
整段带进文件名会得到 ``03.of.12`` 这种没法看的结果。''',
    'build_plan._replace': '''把模板里的 ``{字段}`` / ``{字段:格式}`` 替换成实际值。

取不到值的字段替换成空串而不是保留原样：保留 ``{year}`` 会让文件名
里出现花括号（Windows 合法但极难看），而空串配合模板里的分隔符
最多留下一个多余空格。

``spec`` 里含 ``d`` 时先转 int：``format("03", "02d")`` 会抛异常，
而 ``{曲目:02d}`` 是最常用的写法之一。''',
})

# ------------------------------------------------------------------ core/script.py / tags.py / text.py
add('src/seqaudio/core/script.py', {
    'has_traditional': '''文本里是否含繁体字（用「转简体后是否变化」判断）。

用转换结果比对而不是维护一张繁体字表：OpenCC 的词表比手写表全得多，
而且能处理「一简对多繁」这类只有词组上下文才能判准的情况。''',
})

add('src/seqaudio/core/tags.py', {
    'WriteOutcome.__init__': '''构造写盘结果：是否成功、说明、实际写入的字段名。

``written or []``：调用方常传 ``None`` 表示「没记录」，存成 ``None``
会让下游的 ``len(outcome.written)`` 直接抛异常。''',
})

add('src/seqaudio/core/text.py', {
    '_is_ascii': '''是否全部为 ASCII 字符（用于决定要不要走兼容编码分支）。

空串返回 ``True``：没有非 ASCII 字符需要处理，这与「全是 ASCII」
在编码决策上是同一件事。''',
})

# ------------------------------------------------------------------ core/uninstall.py
add('src/seqaudio/core/uninstall.py', {
    'install_dir_from_registry': '''从注册表读安装目录（卸载信息里的 InstallLocation）。

只查 ``HKCU``：本程序按用户安装，机器级键里通常没有条目；
查 HKLM 需要管理员权限，在标准用户下会抛 ``PermissionError``。

任何 ``OSError``（键不存在、无权限、值缺失）一律返回 ``None``：
这个函数用于「帮助用户找到安装位置」，找不到就退化成让用户自己选。''',
    'start_menu_shortcut': '''开始菜单快捷方式的预期路径。

``APPDATA`` 取不到时返回相对路径（不是 ``None``）：调用方只用它做
「是否存在」判断与提示文案，给一个不可能存在的路径等价于「没有」。''',
})

# ------------------------------------------------------------------ core/watermark.py
add('src/seqaudio/core/watermark.py', {
    'CleanResult.changed': '''是否发生了实际改动（有任一字段被清洗过）。''',
    'compile_patterns': '''把用户填的屏蔽词编译成正则；单条非法就跳过。

``re.IGNORECASE`` 是刻意开的：站点广告词大小写混写很常见
（``WWW.XXX.COM`` / ``www.xxx.com``），区分大小写会漏掉一半。

逐条 ``except re.error`` 而不是整批失败：用户手填的屏蔽词里出现
一个未闭合的括号就整批失效，会让「自定义屏蔽词」功能完全不能用。''',
    'is_watermark': '''判断文本是否命中任一屏蔽词模板。''',
    '_strip_tail_suffix': '''去掉标题尾部的「- 站点名」式推广后缀。

先找尾段分隔符、再判断尾段本身是不是广告：只有尾段命中才截断。
不做这个二次判断的话，``七里香 - 现场版`` 这种正常标题会被当成广告砍掉。''',
    'clean_text._replace': '''把命中的括号段落整体删除（含括号本身）。

``return match.group(0)`` 保留原样：命中说明括号内容不是广告，
此时要原封不动返回（包括括号），删掉括号会让「(Live)」变成「Live」。''',
})

# ------------------------------------------------------------------ core/writer.py
add('src/seqaudio/core/writer.py', {
    '_absolute_no_symlink': '''取绝对路径（解析符号链接/短名）；失败时退回原路径。

``resolve()`` 在路径不存在或盘符离线时会抛 ``OSError``：写盘前做路径
安全检查是「尽力而为」，取不到绝对路径就用原值继续，不能因此拒绝写盘。''',
    '_write_on_copy': '''在副本上写标签，成功后再替换原文件（返回 ``WriteOutcome``）。

这是写盘安全的核心：直接改原文件时，一旦中途断电或写标签库抛异常，
用户会得到一个标签损坏、甚至无法解码的音频文件。写副本 + 原子替换
保证「要么完整成功，要么原文件分毫未动」。''',
})


def main() -> None:
    out = Path('tools/docs_batch7.json')
    out.write_text(json.dumps(SPEC, ensure_ascii=False, indent=2), encoding='utf-8')
    print('写入 ' + str(out) + '：' + '，'.join(f'{k.split("/")[-1]} {len(v)}' for k, v in SPEC.items()))


if __name__ == '__main__':
    main()
