# 第三方组件与授权声明

音序管家（SeqAudio Manager）本体以 **GNU General Public License v3.0**
（`GPL-3.0-or-later`）授权分发，协议全文见 `assets/LICENSE`。
本文件列出随软件分发的所有第三方组件、其授权类型、分发义务，以及本项目的合规做法。

> **合规结论（先说结论）**
>
> 1. 全部运行时组件的授权都与 GPL-3.0-or-later **兼容**，不存在授权冲突。
> 2. **内置 ffmpeg 是 GPLv3 构建**（不是 LGPL）—— 这是本文件 v1.8.4 修正的最重要一条。
> 3. 唯一需要主动履行义务的是 **Qt/PySide6 的 LGPL-3.0**：必须保持动态链接、
>    不修改 Qt 源码，并提供替换 Qt 库的途径（见下文第 2 节）。
> 4. 8 款字体全部为 SIL OFL 1.1，允许随任意软件分发与商用，只需保留授权文本。

---

## 1. 运行时依赖（随软件分发）

| 组件 | 版本 | 授权 | 用途 | 与本项目 GPLv3 的兼容性 |
|---|---|---|---|---|
| **PySide6 / Qt 6** | 6.12.0 | **LGPL-3.0-only**（或 GPL-2.0 / GPL-3.0 / 商业授权，由使用者择一） | 图形界面 | ✅ 兼容。按 LGPL-3.0 第 4 条履行义务（见第 2 节） |
| **shiboken6** | 6.12.0 | LGPL-3.0 / GPL-2.0 / GPL-3.0 | PySide6 的 C++ 绑定层 | ✅ 同上 |
| **mutagen** | 1.48.1 | **GPL-2.0-or-later** | 音频标签读写（FLAC/APE/WV/TTA/DSF/MP3/MP4/OGG） | ✅ 兼容（GPLv2-or-later 可升级到 v3） |
| **NumPy** | 2.5.4 | **BSD-3-Clause**（聚合授权：BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0） | 频谱分析、播放内核环形缓冲 | ✅ 宽松授权，仅需保留版权声明 |
| **sounddevice** | 0.5.6 | **MIT** | PortAudio 的 Python 绑定 | ✅ 宽松授权 |
| **PortAudio**（DLL） | 随 sounddevice wheel 提供 | **MIT** | 音频输出（WASAPI / DirectSound / MME / WDM-KS / ASIO） | ✅ 宽松授权，见第 4 节 |
| **imageio-ffmpeg** | 0.7.0 | **BSD-2-Clause** | 仅提供 ffmpeg 可执行文件的下载/打包封装 | ✅ 宽松授权 |
| **FFmpeg** | 7.1（gyan.dev essentials build） | **GPL-3.0-or-later**（因构建含 `--enable-gpl` 与 libx264/libx265） | 解码 DSD/APE/WV/FLAC/WAV 做频谱分析 | ✅ 兼容，见第 3 节 |
| **sacd_extract** | 0.3.9.3-107（Windows x64） | **GPL-2.0** | 读取 SACD ISO 曲目表、导出分轨 DSF | ✅ 兼容。授权全文见 `assets/tools/LICENSE-sacd_extract.txt` |

### 为什么"兼容"这件事对本项目不构成额外负担

本项目本身就是 GPL-3.0-or-later，因此所有 GPL 系组件（mutagen、ffmpeg、sacd_extract）
与本体的授权**同向**，不产生"要不要开源"的新义务 —— 本项目的源码本来就按 GPLv3 公开。
真正需要单独履行义务的只有 **LGPL 的 Qt**（它允许闭源使用，但要求保持可替换性）。

---

## 2. Qt / PySide6 的 LGPL-3.0 义务（唯一需要主动合规的项）

LGPL-3.0 允许把库链接进专有程序，但要求最终用户**能够替换该库**。本项目的做法：

| LGPL-3.0 要求 | 本项目的履行方式 |
|---|---|
| 动态链接（而非静态链接）Qt | PySide6 以 `.pyd` / `.dll` 形式随包分发，运行时动态加载；**未做静态链接** |
| 不修改 Qt 源码 | 未修改任何 Qt / PySide6 / shiboken6 源码或二进制 |
| 告知用户使用了 LGPL 组件 | 本文件；「关于」对话框的第三方声明页 |
| 提供替换库的途径 | 便携版：直接替换 `_internal/PySide6/*.pyd` 与 Qt DLL 即可；安装版：替换安装目录下同名文件。用户可从 <https://pypi.org/project/PySide6/> 获取任意版本 |
| 提供 LGPL 全文 | <https://www.gnu.org/licenses/lgpl-3.0.html>；Qt 的 LGPL 声明见 <https://www.qt.io/licensing/open-source-lgpl-obligations> |
| 允许反向工程以调试修改后的库 | 本项目的 EULA / 免责声明中未禁止此行为 |

> 注：PySide6 也提供 GPL-3.0 授权选项。本项目选择 LGPL-3.0 路径，因为它对下游
> 分发者更宽松，且与 GPLv3 本体兼容。

---

## 3. FFmpeg 授权（v1.8.4 重要更正）

### 3.1 事实

内置 ffmpeg 来自 `imageio-ffmpeg` 0.7.0 打包的 **gyan.dev "essentials" 构建**，
其 `-version` 输出的 configuration 含：

```
--enable-gpl --enable-version3 --enable-libx264 --enable-libx265 --enable-libxvid ...
```

gyan.dev 官方页面明确写着：**"All builds are 64-bit, static and licensed as GPLv3"**。

因此该二进制是 **GPLv3**，不是此前版本声称的 "LGPL-2.1-or-later"。
**这是一处真实的授权文档错误，已在 v1.8.4 更正。**

### 3.2 是否影响本项目？

不影响。本项目是 GPL-3.0-or-later，与 GPLv3 的 ffmpeg 构建**同授权方向**，
分发时两者义务一致（提供源码）。项目**不修改 ffmpeg 源码**，仅以独立进程调用其命令行。

### 3.3 分发义务

| 义务 | 履行方式 |
|---|---|
| 提供 ffmpeg 源码（含构建配置） | 见下方源码获取途径；构建由 gyan.dev 完成，其源码对应关系公开 |
| 保留 GPL 声明与授权全文 | <https://ffmpeg.org/legal.html>、<https://www.gnu.org/licenses/gpl-3.0.html> |
| 标注本项目的修改 | 未修改 ffmpeg 源码 |

**ffmpeg 源码获取途径**（GPLv3 第 6 条要求的书面要约）：

- 上游源码：<https://ffmpeg.org/download.html> → <https://git.ffmpeg.org/ffmpeg.git>
- 本项目使用的具体构建：gyan.dev essentials build 7.1，
  构建配置见 `ffmpeg -version` 输出的 configuration 行，
  源码对应 commit 见 <https://www.gyan.dev/ffmpeg/builds/>
- 如需本项目所用二进制的完整对应源码包，可提交 issue 索取，
  本项目将提供与二进制完全对应的源码归档。

### 3.4 如果将来要换回 LGPL 构建

本项目只用 ffmpeg 做**解码**，不需要 libx264/libx265 等编码组件。
若法务上希望改成 LGPL 构建，可：

1. 换成明确标注 `--disable-gpl` 的构建（如 BtbN 的 `ffmpeg-master-latest-win64-lgpl`）；或
2. 自行编译 `--disable-gpl --disable-nonfree --disable-encoders` 的精简构建（体积也能从 83 MB 降到约 30 MB）。

这两种做法都不影响现有调用代码，因为命令行参数只用解码侧选项。

---

## 4. PortAudio 与 ASIO 二进制

本项目通过 `sounddevice`（MIT）调用 PortAudio 的预编译二进制。`sounddevice` 的 wheel
在 `_sounddevice_data/portaudio-binaries/` 下自带多个平台变体，其中 Windows x64 有：

| 文件 | 何时加载 | 说明 |
|---|---|---|
| `libportaudio64bit.dll` | 默认 | PortAudio 官方构建（WASAPI / DirectSound / MME / WDM-KS） |
| `libportaudio64bit-asio.dll` | 环境变量 `SD_ENABLE_ASIO` 存在时 | 额外编入 ASIO hostapi 的同一 PortAudio 构建 |

**授权**：PortAudio 本体为 **MIT License**（Ross Bencina、Phil Burk）。
`sounddevice` 的二进制 README 原文即写明 "PortAudio ... MIT License"。

**分发立场**：

- 两个 DLL 均来自 `sounddevice` 官方 wheel，**本项目中未做任何修改**，
  仅以动态链接方式调用，不分发 PortAudio 源码；
- 安装包/便携包里 `libportaudio64bit.dll` 与 `libportaudio64bit-asio.dll` **两个都在场**
  （由 `build.py` 的 `PORTAUDIO_KEEP` 断言保证），进程实际加载哪一个由 `SD_ENABLE_ASIO` 决定；
- **本项目不编译 ASIO 变体**：`libportaudio64bit-asio.dll` 是 wheel 里现成的二进制，
  既不重新编译、也不修改，更不随包附带任何 ASIO 头文件；
- **不分发、不编译、不打包 Steinberg ASIO SDK**：ASIO 商标与 SDK 授权归
  Steinberg Media Technologies GmbH，其专有许可与 GPL-3.0-or-later 不兼容。
  本项目**不提供** ASIO SDK 的下载指引，也不包含任何 SDK 头文件或桩代码；
- ASIO 能力完全取决于用户机器上**已安装的驱动**与 wheel 自带的那个二进制，
  程序只做"有就用、没有就置灰并说明原因"，不静默降级；
- 若将来确需自行编译带 ASIO 的 PortAudio，必须先取得法务结论后再动工，
  并同步更新本文件。

---

## 5. 字体（全部 SIL Open Font License 1.1）

| 字体 | 文件 | 随包用途 | 授权文本 |
|---|---|---|---|
| Noto Sans SC（Regular / Bold） | `NotoSansSC-Regular.otf` / `NotoSansSC-Bold.otf` | 中文无衬线（**默认界面字体**） | `OFL-NotoSansSC.txt` |
| 霞鹜文楷 LXGW WenKai（Regular） | `LXGWWenKai-Regular.ttf` | 中文楷体（可选） | `OFL-LXGWWenKai.txt` |
| 得意黑 Smiley Sans（Oblique） | `SmileySans-Oblique.ttf` | 中文展示（可选） | `OFL-SmileySans.txt` |
| Inter（Variable） | `Inter-Variable.ttf` | 西文 UI（可选） | `OFL-Inter.txt` |
| IBM Plex Sans | `IBMPlexSans.ttf` | 西文 UI（可选） | `OFL-IBMPlexSans.txt` |
| JetBrains Mono（Regular / Bold） | `JetBrainsMono-Regular.ttf` / `JetBrainsMono-Bold.ttf` | 等宽（**默认数据字体**） | `OFL-JetBrainsMono.txt` |
| Fira Code | `FiraCode.ttf` | 等宽连字（可选） | `OFL-FiraCode.txt` |
| Cascadia Code | `CascadiaCode.ttf` | 等宽连字（可选） | `OFL-CascadiaCode.txt` |

### OFL 1.1 的商用与分发结论

**允许**：随任意软件（含商业软件）免费分发、嵌入、捆绑销售，无需支付费用或取得授权。
**允许**：商业使用，包括在公司内部与商业产品中使用。
**唯一硬性义务**：保留授权文本与版权声明（已随包放在 `assets/fonts/OFL-*.txt`）。

**禁止**：单独售卖字体文件本身；使用保留字体名（Reserved Font Name）发布修改版本。
本项目**未修改任何字体的字形**，也未重命名，因此不触发保留字体名条款。

> 逐字体核实：上述 8 款均以 OFL 1.1 发布，无一款为"仅限个人使用"或"禁止商用"授权。
> `OFL-*.txt` 文件与字体文件一一对应，构建时按文件名清单断言（见 `tests/test_v182.py`）。

---

## 6. 构建期工具（**不随软件分发**）

| 工具 | 授权 | 用途 |
|---|---|---|
| PyInstaller | GPL-2.0-or-later + **特别例外条款** | 打包为 Windows 可执行文件 |
| py7zr | LGPL-2.1-or-later | 生成便携版 `.7z` 与安装包载荷 |
| Pillow | MIT-CMU（HPND 系） | 生成应用图标（`tools/make_icon.py`） |
| SciPy | BSD-3-Clause | 图标抠图的形态学运算 |
| Nuitka（可选） | Apache-2.0 | 备选打包器 |

> PyInstaller 的例外条款明确允许把打包后的程序以**任意授权**分发，
> 包括 GPLv3，因此不影响本项目的授权选择。
> 以上工具只在构建机上运行，其代码不进安装包。

---

## 7. 数据来源（联网功能，可选）

| 服务 | 用途 | 条款 |
|---|---|---|
| MusicBrainz | 录音/发行版元数据 | 数据为 CC0 / 公共领域；API 使用须遵守其速率限制（本项目已限流 1 req/s） |
| Cover Art Archive | 封面图片 | 各封面版权归原权利人，本项目仅作展示与本地缓存 |
| LRCLIB | 同步歌词 | 开放歌词库，遵循其服务条款 |
| iTunes Search API | 元数据补充 | Apple 公开 API，仅用于检索 |
| 网易云音乐公开接口 | 元数据/封面补充 | 仅读取公开数据，不绕过付费内容 |

**隐私声明**：软件不上传任何音频文件、文件列表或个人信息。
联网仅发送「歌名 / 歌手 / 专辑」等检索关键词。断开网络后，除联网匹配与歌词下载外，
全部功能仍可正常使用（本地鉴定、去重、标签编辑、播放）。

---

## 8. 参考实现（未复制代码）

均衡器的**中心频率**采用音频行业通用的 1/3 倍频程标准频点表
（IEC 61260 / ISO 266，20 Hz–20 kHz 共 31 段）。此前版本曾采用半倍频程 20 段频点表：

```
22 / 31 / 42 / 63 / 88 / 125 / 177 / 250 / 350 / 500 /
710 / 1k / 1.4k / 2k / 2.8k / 4k / 5.6k / 8k / 11k / 16k Hz
```

该频点表在 Diamond Cut 20-Band Graphic EQ 的公开文档、FxSound
（github.com/fxsound2/fxsound-app，仓库 LICENSE 为 **AGPL-3.0**；官网宣传页写作
GPL-3.0，以仓库为准）等项目中公开可见。

本项目**仅采用频点数值**（事实性数据：一组中心频率，不构成对程序表达的复制），
未复制上述项目的任何源代码、预设资源或界面素材，因此不产生授权义务。
DSP 仍是自研的 `BiquadEq`（重叠保留法 + 自算 biquad 级联频响，见
`src/seqaudio/player/dsp.py`）；内置预设曲线是本项目自建的听感起点数值。

---

## 9. 授权文本在哪里

| 组件 | 随包位置 |
|---|---|
| 本项目 GPL-3.0 | `assets/LICENSE`（安装后在程序目录 `assets/LICENSE`） |
| 字体 OFL 1.1 | `assets/fonts/OFL-*.txt`（8 份，与字体一一对应） |
| sacd_extract GPL-2.0 | `assets/tools/LICENSE-sacd_extract.txt` |
| Qt / PySide6 LGPL-3.0 | 不随包附全文，指向 <https://www.gnu.org/licenses/lgpl-3.0.html> 与 <https://www.qt.io/licensing> |
| FFmpeg GPL-3.0 | 不随包附全文，指向 <https://ffmpeg.org/legal.html> |
| NumPy / sounddevice / PortAudio 等宽松授权 | 其版权声明随 wheel 元数据分发；本文件已列明 |

> 如需完整的第三方源码归档（GPLv3 第 6 条书面要约），可提交 issue 索取。

---

*最后核对日期：2026-12-08（v1.8.4）*
*核对方法：读取各包 `importlib.metadata` 的 License-Expression 字段、
检查随包 LICENSE 文件、实跑 `ffmpeg -version` 读取构建配置、查阅上游项目页面。*
