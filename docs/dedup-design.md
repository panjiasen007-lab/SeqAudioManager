# 音序管家 一键去重 增量设计

> 版本：v1.9.0 增量 · 设计日期 2025-12-07 · 依据 `docs/dedup-prd.md`
> 所有数值标注「设计基线」者均为经验取值，工程师实测后可上调/下调并在 PR 说明中注明。

---

## 1. 实现方案总述

新增独立模块 `core/dedup.py`（纯 core，不 import ui/pipeline），以「比较节点」为最小单位四档递进判定：D1 字节抽样哈希（复用 `health._quick_digest`）→ D2 chroma 内容指纹（numpy + ffmpeg 子进程，无第三方音频库）→ D3 标签聚合 → D4 文件名基干。指纹结果按 `sha1(路径|大小|mtime|算法版本)` 落 `cache/dedup/` 增量复用。UI 新增 `DedupDialog`（左右分栏审查）+ `DedupScanWorker`（QThread 四阶段，接 `stop()`），清理复用 `quarantine` 三级安全语义。`core/health.py::find_duplicates()` **一行不改**，v1.8.2 行为零风险。

**分层依赖（单向）**：`core/dedup.py` → `core/{health,model,paths,quarantine,authenticity,config}`；`ui/dedup.py` / `ui/worker.py` → `core/dedup.py`。core 层不得反向依赖 ui。

---

## 2. 文件变更清单

| 路径 | 新增/修改 | 职责 |
| --- | --- | --- |
| `src/seqaudio/core/dedup.py` | **新增** | 全部判定逻辑：常量、5 个 dataclass、指纹算法、四档判定、R1–R6 组合、keep 规则、校验、CSV 导出 |
| `src/seqaudio/ui/dedup.py` | **新增** | `DedupDialog`：分组列表 + 组内对比表 + 保留单选 + 清理方式三选一 + 结果汇总 |
| `src/seqaudio/ui/worker.py` | 修改（末尾追加） | `DedupScanWorker(QThread)`：四阶段进度、线程池并发、可取消 |
| `src/seqaudio/ui/main_window.py` | 修改 | 按钮/菜单/命令面板入口、`run_dedup()`、`stop()` 接线、清理执行与 `model.remove_tracks` |
| `src/seqaudio/core/config.py` | 修改 | `Settings` 新增 6 个字段 + `from_dict` 钳制段 |
| `src/seqaudio/ui/settings_panel.py` | 修改 | 「扫描与过滤」卡片新增去重参数组 + 阈值三档预设 |
| `src/seqaudio/ui/i18n.py` | 修改 | 新增约 30 条 `dedup_*` 词条（8 语言） |
| `tests/test_dedup.py` | **新增** | 真实样本单测：D1/D2/D4/base_stem/keep/validate/CUE |
| `docs/dedup-design.md` | **新增** | 本文档 |
| `docs/dedup-class-diagram.mermaid` | **新增** | 类图（本文 §3 抽取） |
| `docs/dedup-sequence-diagram.mermaid` | **新增** | 时序图（本文 §5 抽取） |
| `src/seqaudio/core/health.py` | **不改** | 明确不动，`find_duplicates` 保持 v1.8.2 行为 |

---

## 3. 数据结构

### 3.1 `Fingerprint`（缓存单元）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `algo` | `str` | 算法版本号，`DEDUP_ALGO_VERSION`，不匹配即整体失效 |
| `seg_seconds` | `int` | 每段秒数（默认 20），不匹配即失效 |
| `segments` | `list[list[list[float]]]` | `[段][帧][12]` chroma，逐帧 L2 归一化后按 8 帧聚合 |
| `valid_frames` | `list[int]` | 每段非零能量帧数；`0` 表该段静音/解码失败，**不参与相似度** |

方法：`to_dict() -> dict` / `from_dict(data) -> Optional[Fingerprint]`（结构不对返回 `None`，不抛异常）、`is_empty -> bool`（全部段 `valid_frames == 0`）。

### 3.2 `DedupItem`（比较节点 + 表格行）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `key` | `str` | 节点键：`str(path.resolve()).lower()`（CUE 分轨共享同一 key，天然聚合） |
| `track` | `Track` | 代表曲目（CUE 聚合时取 `cue_track` 最小者） |
| `members` | `list[Track]` | 同 key 的全部条目；`len > 1` 即 CUE 分轨聚合 |
| `tier` | `str` | `"D1" / "D2" / "D3" / "D4"` |
| `confidence` | `float` | 归属档位内的置信度 |
| `evidence` | `str` | 判定依据文案（仿 `health.DuplicateGroup.detail`） |
| `fingerprint` | `Optional[Fingerprint]` | D2 计算后回填，供组内复用避免重复比对 |
| `keep` | `bool` | 组内保留（单选语义，一组恰一条为真） |
| `selected` | `bool` | 「处理」勾选，D3/D4 默认 `False` |

属性：`path -> Path`、`size -> int`（`stat` 失败返回 0）、`duration -> float`、`fmt -> str`（`path.suffix.lower()`）、`is_lossless -> bool`、`album_line -> str`。

### 3.3 `DedupGroup`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `gid` | `int` | 组号，从 1 递增（UI 显示顺序） |
| `tier` | `str` | 组标签＝组内**最强档**（D1 > D2 > D3 > D4） |
| `items` | `list[DedupItem]` | `len >= 2`，且 `key` 两两不同（R6） |
| `detail` | `str` | 组级依据，如「D1×4、D2×1 · 不同格式同一录音」 |
| `wasted_bytes` | `int` | 默认全保留外全部处理时的可释放字节 |
| `mixed` | `dict[str, int]` | `{"D1":4,"D2":1}`，用于 UI 依据栏与 R3 |

属性：`keep_item -> Optional[DedupItem]`、`selected_items -> list[DedupItem]`、`reclaimable_bytes -> int`（按当前勾选实算）、`is_strong -> bool`（`tier in ("D1","D2")`）。

### 3.4 `DedupOptions`

| 字段 | 类型 | 默认 | 来源 |
| --- | --- | --- | --- |
| `segments` | `int` | 3 | `settings.dedup_fingerprint_segments` |
| `seg_seconds` | `int` | 20 | `settings.dedup_fingerprint_seconds` |
| `threshold` | `float` | 0.92 | `settings.dedup_similarity_threshold` |
| `cross_format` | `bool` | `True` | `settings.dedup_cross_format` |
| `include_suspect` | `bool` | `False` | `settings.dedup_include_suspect` |
| `keep_rule` | `str` | `"quality"` | `settings.dedup_keep_rule` |
| `workers` | `int` | `max(2, settings.concurrency)` | 并发解码数 |
| `ffmpeg` | `Optional[str]` | `find_ffmpeg()` | 绝对路径；`None` → 降级 D1+D3+D4 |

方法：`@classmethod from_settings(settings) -> DedupOptions`。

### 3.5 `DedupResult`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `groups` | `list[DedupGroup]` | 按 `tier` 强度、再按 `wasted_bytes` 降序 |
| `scanned` | `int` | 参与比较的节点数 |
| `unreadable` | `int` | 指纹失败/文件不可读节点数 |
| `ffmpeg_missing` | `bool` | `True` 时 UI 顶部提示「已降级为标签/文件名判定」 |
| `cancelled` | `bool` | 取消后**仍携带已完成分组**，UI 标注「扫描未完成」 |
| `elapsed` | `float` | 秒 |

属性：`total_wasted -> int`、`reclaimable -> int`、`strong_groups -> list[DedupGroup]`。

### 3.6 类图

```mermaid
classDiagram
    class Fingerprint {
        +str algo
        +int seg_seconds
        +list segments
        +list valid_frames
        +to_dict() dict
        +from_dict(data)$ Fingerprint
        +is_empty() bool
    }

    class DedupItem {
        +str key
        +Track track
        +list members
        +str tier
        +float confidence
        +str evidence
        +Fingerprint fingerprint
        +bool keep
        +bool selected
        +path() Path
        +size() int
        +duration() float
        +fmt() str
        +is_lossless() bool
    }

    class DedupGroup {
        +int gid
        +str tier
        +list items
        +str detail
        +int wasted_bytes
        +dict mixed
        +keep_item() DedupItem
        +selected_items() list
        +reclaimable_bytes() int
        +is_strong() bool
    }

    class DedupOptions {
        +int segments
        +int seg_seconds
        +float threshold
        +bool cross_format
        +bool include_suspect
        +str keep_rule
        +int workers
        +str ffmpeg
        +from_settings(settings)$ DedupOptions
    }

    class DedupResult {
        +list groups
        +int scanned
        +int unreadable
        +bool ffmpeg_missing
        +bool cancelled
        +float elapsed
        +total_wasted() int
        +reclaimable() int
    }

    class FingerprintCache {
        -Path root
        +get(item, opts) Fingerprint
        +put(item, fp) void
        +clear() int
    }

    class DedupEngine {
        +find_dedup_groups(tracks, settings, cancel, progress)$ DedupResult
        +decode_mono(path, ffmpeg, start, seconds)$ ndarray
        +chroma(pcm)$ ndarray
        +segment_starts(total, seconds)$ list
        +segment_similarity(a, b)$ float
        +similarity(fa, fb)$ float
        +fingerprint(path, info, opts)$ Fingerprint
        +base_stem(stem)$ str
        +keep_index(item, rule)$ tuple
        +validate_selection(groups)$ list
        +export_groups_csv(groups, path)$ Path
    }

    class DedupScanWorker {
        +Signal phaseChanged
        +Signal progressChanged
        +Signal groupFound
        +Signal finishedAll
        +Signal failed
        +run() void
        +cancel() void
    }

    class DedupDialog {
        +list groups
        +str mode
        +bool confirmed
        +exec() int
        +_on_item_keep(item) void
        +_on_select_all_strong() void
        +_refresh_buttons() void
    }

    class Settings {
        +int dedup_fingerprint_seconds
        +int dedup_fingerprint_segments
        +float dedup_similarity_threshold
        +bool dedup_cross_format
        +bool dedup_include_suspect
        +str dedup_keep_rule
    }

    class Track {
        +Path path
        +TrackInfo info
        +Tags working
        +int cue_track
        +CueSheet cue
    }

    DedupGroup "1" o-- "2..*" DedupItem : items
    DedupItem --> Track : track
    DedupItem --> Fingerprint : fingerprint
    DedupResult "1" o-- "*" DedupGroup : groups
    DedupOptions ..> Settings : from_settings
    DedupEngine ..> FingerprintCache : uses
    DedupEngine ..> DedupOptions : uses
    DedupScanWorker ..> DedupEngine : calls
    DedupDialog ..> DedupGroup : renders
    DedupScanWorker --> DedupResult : emits
```

---

## 4. 核心算法

### 4.1 常量（`core/dedup.py` 顶部）

```python
DEDUP_ALGO_VERSION = "cd1"        # 语义/参数变更必须 +1，缓存全量失效
FINGERPRINT_SR = 16_000
N_FFT = 4096
HOP = 2048
FMIN_HZ, FMAX_HZ = 55.0, 2000.0
AGG_FRAMES = 8
SEGMENT_RATIOS = (0.15, 0.50, 0.85)
DEFAULT_THRESHOLD = 0.92
D1_CONF, D4_MAX_CONF, D3_MAX_CONF, D2_MAX_CONF = 0.99, 0.60, 0.85, 0.98
D3_DURATION_GATE = 3.0            # 秒
D4_DURATION_GATE = 1.0            # 秒，仅加分
```

### 4.2 三条硬约束（不可协商，违反即产生「空 == 空」误判）

| # | 约束 | 实现位置 | 后果 |
| --- | --- | --- | --- |
| **H1** | `similarity()` 必须排除零能量帧/段；**三段全无效返回 `0.0`，绝不返回 `1.0`** | `segment_similarity` / `similarity` | 两个静音文件否则会以 cos=1.0 判为同源，批量误删 |
| **H2** | `fingerprint()` 解码样本数 `< N_FFT` 返回 `None` | `decode_mono` + `fingerprint` | 空不得等于空：0 秒/损坏文件不参与 D2 |
| **H3** | 比对按 `min(len(A), len(B))` 对齐；段起点 `clamp(int(ratio*total), 0, total - n_fft)` | `similarity` / `segment_starts` | 不同编码器尾部补零帧数不等；85% 段在短音频上越界 |

**ffmpeg 调用**：一律 `seqaudio.core.authenticity.find_ffmpeg()` 返回的**绝对路径**，`"ffmpeg"` 硬编码会 `FileNotFoundError`（`imageio_ffmpeg` 的 exe 不在 PATH）。子进程必须带 `creationflags=CREATE_NO_WINDOW`，`timeout=30`。

### 4.3 函数签名与关键逻辑

```python
def decode_mono(path: Path, ffmpeg: str, start: float, seconds: float) -> Optional[np.ndarray]:
    """解码一段为 16 kHz 单声道 float32（s16le → /32768）。H2 在此生效。"""
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error",
           "-ss", f"{max(0.0, start):.3f}", "-t", f"{seconds:.3f}",
           "-i", str(path), "-map", "0:a:0", "-ac", "1",
           "-ar", str(FINGERPRINT_SR), "-f", "s16le", "-"]
    # 超时 / OSError / returncode!=0 / 空 stdout / pcm.size < N_FFT  → None

def chroma(pcm: np.ndarray) -> np.ndarray:
    """PCM → (M,12)。STFT(4096/2048) → 频率折叠到 MIDI 半音类 0..11
    → 逐帧 L2 归一化 → 按 AGG_FRAMES 聚合平均 → 再归一化。
    整段静音时返回全零行（不是空矩阵），由 valid_frames 标记无效。"""

def segment_starts(total_samples: int, seconds: float) -> list[int]:
    window = int(FINGERPRINT_SR * seconds)
    upper = max(0, total_samples - window)
    return [max(0, min(int(r * total_samples), upper)) for r in SEGMENT_RATIOS]

def segment_similarity(a, b) -> float:
    """单段对角余弦。H1+H3：
    n = min(len(a), len(b))；mask = (|a_i|>eps) & (|b_i|>eps)；
    mask.sum()==0 → 0.0（该段无效）；否则 mean(dot(a_i,b_i) for masked)。"""

def similarity(fa: Fingerprint, fb: Fingerprint) -> float:
    """段级相似度取**中位数**（单段易被前奏静音/掌声/淡出污染）。
    逐段 segment_similarity，剔除 ==0.0 的无效段；
    有效段数 == 0 → **0.0**（H1 底线）。"""

def fingerprint(path, info, opts) -> Optional[Fingerprint]:
    """按时长取 3 段起点解码 → chroma → 组装；任一段可解码即返回（不全失败）；
    decode_mono 全返回 None → None（H2）。总时长 < 0.5 s 直接 None。"""
```

**D1（复用 `health._quick_digest`）**：按 `st_size` 分桶 → 桶内 `_quick_digest(path, size)` → 同值成组。`digest == ""`（读失败）跳过。

**D4 文件名基干（已证伪 PRD 原方案，改用下列实现）**

> 原方案「`_normal()` + `SequenceMatcher ≥ 0.90`」实测：`'Song - Copy'` vs `'Song'` 仅 0.778（**漏报**），`'01 序曲'` vs `'02 序曲'` 高达 0.875（**假阳性**）。故判据改为「剥副本标记后的基干相等」，`SequenceMatcher` 只作置信度加分，不再作判据。

```python
CASE_MARK = re.compile(
    r"(?i)(\s*[-_]?\s*(copy|副本|拷贝)\s*\d*|\s*\(\s*\d+\s*\)|\s*\[\s*\d+\s*\]|\s*_\d+)\s*$"
)

def base_stem(stem: str) -> str:
    """反复剥掉尾部副本标记（最多 4 轮，覆盖 'Song - Copy (2)'）。
    剥空则回退原 stem —— 防止 'Copy' 这类纯标记文件名归一化后互相命中。"""
    s = stem
    for _ in range(4):
        t = CASE_MARK.sub("", s).strip()
        if t == s:
            break
        s = t
    return s or stem
```

判定：`_normal(base_stem(a)) == _normal(base_stem(b))` → D4 命中。置信度 `0.40 + 0.10*sm_ratio + 0.05*(同字节数) + 0.05*(Δdur ≤ 1 s)`，上限 `0.60`。空 stem 两侧任一为空则直接不命中。

**D3（标签聚合）**：键 = `(_normal(title), _normal(artist))`；**两者任一为空则不成组**（防空标题大爆炸）；额外要求 `|Δdur| ≤ 3.0 s`。置信度 `0.60 + 0.25 * (1 - Δdur/3.0)`。

**D2（指纹聚类 + 完全连通子图校验）**

```
候选对生成：Δdur ≤ max(2.0, 1% × max(dur))；cross_format=False 时 fmt 必须相同
   ↓ S = similarity(fa, fb)；S < threshold 丢弃（落 [0.80,thr) 不降级 D3，本期宁漏不误）
   ↓ 按 S 降序贪心建团：节点加入前必须与团内**每一个**已有成员 S ≥ threshold
```

贪心建团（而非并查集单链传递）实现 R1：构造 `A~B=0.95, B~C=0.95, A~C=0.80` 时不会输出 3 人组，而是 `{A,B}`（C 与 A 不满足，被拒）。置信度 `0.85 + 0.13*(S-thr)/(1-thr)`，上限 `0.98`。

**R1–R6 组合规则**

| 规则 | 实现 |
| --- | --- |
| R1 分档独立 | 四档各自聚类；D2 内部完全连通子图校验；不跨档传递 |
| R2 档位去重 | D3/D4 严格剔除「已进入 D1 或 D2 组」的节点；D2 节点若已属 D1 组，**不新建组**而是并入该 D1 组（R3 的混合组） |
| R3 组内混合 | D1 组接受 D2 成员合并：`tier` 取最强档＝D1，`mixed = {"D1":4,"D2":1}`，`detail` 追加「不同格式，同一录音」 |
| R4 默认勾选 | D1/D2：非保留项 `selected=True`；D3：组可见但 `selected=False`；D4：`include_suspect=False` 时整组不出现在 `groups` |
| R5 CUE 特例 | ① 同 `path` 的 `cue_track` 条目聚合为单节点（`DedupItem.members`）；② 整轨容器与其自身展开分轨因共享同 `path` → 同节点，**永不互为重复**；③ 不同 `path` 的分轨正常比较 |
| R6 不跨同 path | 由节点聚合在构造期保证：`DedupGroup.items` 的 `key` 两两不同，末尾断言校验 |

**`keep_index`（7 项字典序，元组比较，全部「大者胜」）**

```python
DSD_FOLD = {"DSD64": (1, 2_822_400), "DSD128": (1, 5_644_800),
            "DSD256": (1, 11_289_600), "DSD512": (1, 22_579_200)}

def keep_index(item: DedupItem, rule: str = "quality") -> tuple:
    info = item.track.info
    spec = DSD_FOLD.get(info.dsd_rate or "", (info.bit_depth or 0, info.sample_rate or 0))
    tags = item.track.working.filled_ratio() + 0.04 * bool(cover) + 0.04 * bool(lyrics)
    key = (
        int(bool(info.lossless)),                          # 1 无损优先
        spec,                                              # 2 规格更高
        info.bitrate or 0,                                 # 3 码率更高
        int(round((info.duration or 0.0) / 0.30)),         # 4 时长更完整（0.3 s 量化）
        round(tags, 3),                                    # 5 标签更完整
        (-len(item.path.parts), -len(str(item.path))),     # 6 路径更浅更短
        -(item.path.stat().st_mtime_ns if ok else 0),      # 7 修改时间更早
    )
    if rule == "path":  return (key[5],) + key[:5] + key[6:]
    if rule == "space": return (key[0] * -1, -item.size) + key[1:]
    return key
```

`pick_keeper(items, rule)` = `max(items, key=lambda i: keep_index(i, rule))`。时长用 0.30 s 网格量化近似「差 ≤0.30 s 视为平手」（网格边界最多偏差 0.15 s，见 §10 风险 R3）。

**`validate_selection(groups) -> list[str]`**：返回错误文案列表，空列表＝可执行。
1. 每组 `len(selected_items) <= len(items) - 1`，违反 → 「每组必须至少保留一个文件」；
2. 每组 `keep_item is not None` 且该条不 `selected`；
3. `keep_item.key` 与组内 `key` 唯一。

**`export_groups_csv(groups, path)`**：`utf-8-sig`，列 `组号,判定档,置信度,判定依据,文件名,路径,格式,规格,大小,动作,保留项路径`。

---

## 5. 时序图

```mermaid
sequenceDiagram
    autonumber
    actor U as 用户
    participant MW as MainWindow
    participant W as DedupScanWorker
    participant E as core.dedup
    participant C as FingerprintCache
    participant FF as ffmpeg(绝对路径)
    participant D as DedupDialog
    participant Q as quarantine

    U->>MW: 点击「一键去重」(工具栏/菜单/Ctrl+Shift+U)
    MW->>MW: 前置检查：tracks 为空？ffmpeg_available()？
    alt 无曲目
        MW-->>U: 提示「请先添加音频文件或文件夹」
    else ffmpeg 缺失
        MW-->>U: 「内容指纹需要 ffmpeg 解码」＋「仅按标签/文件名判定」
    end

    MW->>W: DedupScanWorker(tracks, DedupOptions.from_settings(settings))
    W->>W: start()；MW.progress 显示、brand_bar 置「去重扫描中」

    Note over W,E: 阶段 1/4 · 构建比较节点
    W->>E: build_items(tracks)
    E->>E: 按 path.resolve().lower() 聚合（CUE 分轨合并）
    E-->>W: items[]；phaseChanged("阶段 1/4 · 构建比较节点")

    Note over W,E: 阶段 2/4 · D1 字节抽样哈希
    W->>E: group_d1(items)
    E->>E: _quick_digest(path, size)（仅同尺寸桶）
    E-->>W: D1 组；progressChanged(done,total)

    Note over W,C: 阶段 3/4 · D2 内容指纹
    loop 每个 item（ThreadPoolExecutor, workers）
        W->>C: get(item, opts)
        alt 缓存命中（sha1 含 algo/size/mtime）
            C-->>W: Fingerprint
        else 未命中
            W->>FF: decode_mono × 3 段（-ss/-t/-map 0:a:0/s16le）
            FF-->>W: PCM(float32) 或 None(H2)
            W->>E: chroma(pcm) → Fingerprint
            W->>C: put(item, fp) 写 cache/dedup/<sha1>.json
        end
        W->>W: isInterruptionRequested() ? 取消剩余 future
        W-->>MW: progressChanged + phaseChanged("阶段 3/4 · 372/1000 · 已发现 18 组")
    end
    W->>E: cluster_d2(items, opts)（候选对→similarity→贪心完全连通子图）
    E-->>W: D2 组

    Note over W,E: 阶段 4/4 · D3/D4 + 组合
    W->>E: group_d3(items) / group_d4(items, include_suspect)
    W->>E: combine(R1–R6) + pick_keeper(keep_rule)
    E-->>W: DedupResult(groups, scanned, cancelled, ffmpeg_missing)
    W-->>MW: finishedAll(result)；MW.progress 复位

    MW->>D: DedupDialog(result, settings, parent=self)
    D->>D: 左树分组列表（档位色标）+ 右表格（保留单选）
    U->>D: 切换保留项 / 勾选处理项 / 试听 10s / 定位 / 看频谱
    D->>D: _refresh_buttons()：validate_selection 非空则禁用「执行清理」
    U->>D: 选「回收站」→ 执行清理
    D-->>MW: accept()，携带 groups + mode

    MW->>MW: paths = 去重后的待处理 path（CUE 聚合只算一次）
    alt mode = 回收站
        MW->>Q: send_to_recycle_bin(paths)（失败回退隔离区）
    else mode = 隔离区
        MW->>Q: QuarantineStore.move_in([(path, verdict, detail)])
    else mode = 彻底删除
        MW->>Q: delete_permanently(paths)（需 confirm_check）
    end
    Q-->>MW: (成功数, 失败清单)
    MW->>MW: stale = [t for t in tracks if not t.path.exists()]
    MW->>MW: model.remove_tracks(stale)
    MW->>MW: _append_log + 写 CSV 到 log_dir()
    MW-->>U: 结果汇总「成功 23 / 失败 1 / 释放 6.4 GB」＋「导出清单」「打开隔离区」

    opt 中途点「停止」
        U->>MW: 停止
        MW->>W: cancel()（stop() 内接线）
        W-->>MW: finishedAll(result[已完成分组], cancelled=True)
        MW->>D: 仍打开对话框，标题标注「扫描未完成」
    end
```

---

## 6. 接入点定位

| 文件 | 函数 / 行号 | 改什么 |
| --- | --- | --- |
| `ui/main_window.py` | L1565 `self.btn_auth = self._button(...)` **之前** | 新增 `self.btn_dedup = self._button(i18n.tr("dedup"), self.run_dedup, ghost=True, i18n_key="dedup")`，`objectName="primary"`，ToolTip「按音频内容指纹找出重复歌曲，默认只移入回收站」 |
| `ui/main_window.py` | L1577 `bottom.addWidget(self.btn_auth)` **之前** | `bottom.addWidget(self.btn_dedup)` |
| `ui/main_window.py` | L1627 `menu.addAction("曲库体检…", self.open_health)` **之后** | `menu.addAction("一键去重…", self.run_dedup)` |
| `ui/main_window.py` | L2534 区域 `self.btn_auth.setEnabled(not running)` **之后** | `self.btn_dedup.setEnabled(not running)` |
| `ui/main_window.py` | L2549 `def stop()` 内 `scan_worker` 块**之后** | `if self.dedup_worker is not None and self.dedup_worker.isRunning(): self.dedup_worker.cancel(); self._dedup_stopped = True; stopped.append("一键去重")` |
| `ui/main_window.py` | L3315 `def run_cleanup()` **之前** | 新增 `run_dedup()`：前置检查 → 起 worker → 连 5 个信号 → `on_dedup_finished()` / `_apply_dedup_cleanup()` |
| `ui/main_window.py` | L2233 `self.model.remove_tracks(stale)` 同法 | 清理后 `stale = [t for t in self.model.tracks() if not t.path.exists()]`；`self.model.remove_tracks(stale)` |
| `ui/main_window.py` | L3488 `add("操作", "清理假无损", "Ctrl+Shift+D", ...)` **之后** | `add("操作", "一键去重", "Ctrl+Shift+U", self.run_dedup)` |
| `ui/main_window.py` | `__init__` 属性区（与 `self.auth_worker = None` 同处） | `self.dedup_worker = None`、`self._dedup_stopped = False` |
| `ui/worker.py` | 文件末尾（L157 `AuthenticityWorker` 之后） | 追加 `class DedupScanWorker(QThread)`，范式照抄：5 个 Signal + `__init__(tracks, options)` + `cancel()` + `run()` 用 `ThreadPoolExecutor(max_workers=options.workers)` + `as_completed` + `isInterruptionRequested()` |
| `core/config.py` | L66 `class Settings` 的「扫描与过滤」段（`cue_split_format` 之后） | 追加 6 个字段 |
| `core/config.py` | L280 起 `from_dict` 钳制段（播放参数钳制之后） | 追加 6 行 `_clamp_*`（`dedup_keep_rule` 用白名单 fallback） |
| `core/config.py` | L251 `to_dict` | **不改**：`asdict(self)` 自动带出新字段 |
| `ui/settings_panel.py` | L86 `self._build_scan_card()` 列表处 | 追加 `self._build_dedup_card()` |
| `ui/settings_panel.py` | L328 `_build_scan_card()` 之后 | 新增 `_build_dedup_card()`：阈值三档预设 `QComboBox`（宽松 0.88/标准 0.92/严格 0.96）+ 段秒/段数 `QSpinBox` + 跨格式/显示疑似 `QCheckBox` + keep_rule `QComboBox` |
| `ui/settings_panel.py` | L1369 `apply_to(settings)` 与 `_sync` 段 | 读写 6 个字段 |
| `ui/i18n.py` | L38 `_TRANSLATIONS` 每个语言块 | 追加 `dedup_*` 词条（§8.3 清单） |
| `core/health.py` | — | **不改**（`_quick_digest` / `_normal` 仅被 import） |
| `ui/track_model.py` | L298 `remove_tracks(tracks) -> int` | **不改**，直接调用 |

---

## 7. 配置项

| 字段 | 类型 | 默认 | 钳制区间 | 说明 |
| --- | --- | --- | --- | --- |
| `dedup_fingerprint_seconds` | `int` | `20` | `[5, 60]`，fallback 20 | 每段解码秒数。越大越稳、越慢 |
| `dedup_fingerprint_segments` | `int` | `3` | `[1, 5]`，fallback 3 | 采样段数；`1` 时相似度=单段值（不取中位数） |
| `dedup_similarity_threshold` | `float` | `0.92` | `[0.80, 0.995]`，fallback 0.92 | D2 判同阈值。实测同源 1.0000 / 异曲 0.0008 |
| `dedup_cross_format` | `bool` | `True` | — | `False` 时 D2 只比较同 `suffix` |
| `dedup_include_suspect` | `bool` | `False` | — | `True` 时展示 D4 组（仍默认不勾选） |
| `dedup_keep_rule` | `str` | `"quality"` | 白名单 `{quality, space, path}`，否则 fallback `quality` | 保留策略预设 |

> 设计基线：阈值沿用实测结论（同源 1.0000 / 异曲 0.0008，中点极宽），0.92 留足余量。UI 三档预设映射 `宽松 0.88 / 标准 0.92 / 严格 0.96`。旧 `config.json` 无需迁移脚本：`from_dict` 只取已知字段，缺失走 dataclass 默认值。

---

## 8. 共享约定

### 8.1 档位常量与颜色映射

| 档 | 常量 | 组标签 i18n | 颜色 | 默认勾选 | 默认可见 |
| --- | --- | --- | --- | --- | --- |
| D1 | `TIER_D1 = "D1"` | `dedup_tier_d1` = 完全相同 | `theme.BAD` | 是 | 是 |
| D2 | `TIER_D2 = "D2"` | `dedup_tier_d2` = 同源 | `theme.WARN` | 是 | 是 |
| D3 | `TIER_D3 = "D3"` | `dedup_tier_d3` = 疑似同曲 | `theme.FG_MUTE` | 否 | 是（展开） |
| D4 | `TIER_D4 = "D4"` | `dedup_tier_d4` = 疑似副本 | `theme.FG_DIM` | 否 | 否（需 `include_suspect`） |

档位强弱序：`TIER_ORDER = ("D1", "D2", "D3", "D4")`；`TIER_COLORS = {"D1": theme.BAD, "D2": theme.WARN, "D3": theme.FG_MUTE, "D4": theme.FG_DIM}`。

### 8.2 缓存目录与键

- 目录：`paths.cache_dir() / "dedup"`（`cache_dir()` 已自带 `mkdir(parents=True)`，子目录需自行 `mkdir`）。
- 文件名：`sha1(f"{DEDUP_ALGO_VERSION}|{abs_path}|{size}|{mtime_ns}").hexdigest() + ".json"`。
- 内容即 `Fingerprint.to_dict()`；`algo` 或 `seg_seconds` 与当前 `DedupOptions` 不符 → 视为未命中并重算。
- JSON 解析失败/键缺失 → 静默重算，**绝不抛出**（缓存损坏不得阻断扫描）。

### 8.3 i18n key（30 条，8 语言 `zh_CN/zh_TW/en/ja/ko/ru/fr/de`）

`dedup`、`dedup_hint`、`dedup_tip_recycle`、`dedup_phase_build`、`dedup_phase_hash`、`dedup_phase_fingerprint`、`dedup_phase_meta`、`dedup_progress`、`dedup_tier_d1`、`dedup_tier_d2`、`dedup_tier_d3`、`dedup_tier_d4`、`dedup_keep`、`dedup_process`、`dedup_audition`、`dedup_locate`、`dedup_spectrum`、`dedup_set_keep`、`dedup_keep_all`、`dedup_filter_strong`、`dedup_filter_all`、`dedup_select_strong`、`dedup_clear_checks`、`dedup_execute`、`dedup_mode_recycle`、`dedup_mode_quarantine`、`dedup_mode_delete`、`dedup_confirm_delete`、`dedup_must_keep_one`、`dedup_result_summary`、`dedup_export`、`dedup_open_quarantine`、`dedup_cancelled`、`dedup_need_ffmpeg`、`dedup_fallback_meta_only`、`dedup_settings_*`。
缺词条走 `tr()` 既有回退到简体中文，**不阻塞** P0 发布。

### 8.4 其它约定

- 算法版本号：`DEDUP_ALGO_VERSION = "cd1"`。**任何影响 `segments` 数值的改动（窗长/跳长/频率范围/聚合帧数/SR）必须 +1**。
- `DedupScanWorker` 信号契约：`phaseChanged(str)`、`progressChanged(int, int)`、`groupFound(object)`、`finishedAll(object)`、`failed(str)`。`finishedAll` **总会**发出（含取消/异常路径），保证 UI 不复位卡死。
- 取消后已完成分组**不丢弃**，`DedupResult.cancelled = True`，对话框标题追加 i18n `dedup_cancelled`。
- 待处理 path 一律先按 `str(path).lower()` 去重再执行清理（CUE 多分轨共享一容器，只移一次）。
- 播放中文件跳过并记入失败清单（复用「删除选中」既有检查）。
- 附属文件跟随复用 `quarantine.COMPANION_SUFFIXES`（`.lrc/.cue/.log/.txt`）。
- core 层禁止 `import` `ui` / `pipeline`；`dedup.py` 允许 `import health`（同层，仅用 `_quick_digest` / `_normal`）。

---

## 9. 任务列表

| ID | 任务 | 涉及文件 | 验收点 | 依赖 |
| --- | --- | --- | --- | --- |
| **T01** | 骨架 + 常量 + 数据结构 | `core/dedup.py` | ① `from seqaudio.core.dedup import Fingerprint, DedupItem, DedupGroup, DedupOptions, DedupResult, DEDUP_ALGO_VERSION, base_stem` 全部可 import，无循环依赖；② 5 个 dataclass 字段与 §3 完全一致，`Fingerprint.to_dict/from_dict` 往返等价，坏输入 `from_dict` 返回 `None` 不抛；③ 所有业务函数留 `raise NotImplementedError` 空壳，`pytest -q` 现有用例零回归 | — |
| **T02** | chroma 指纹核心算法 | `core/dedup.py` | ① 参照 `dedup_reference_impl.py` 实现 `decode_mono/chroma/segment_starts/segment_similarity/similarity/fingerprint`；② ffmpeg 走 `find_ffmpeg()` 绝对路径，**代码中不出现字符串 `"ffmpeg"` 裸调用**；③ 真实 wav 与其 ffmpeg 转出 mp3 128k → `similarity ≥ 0.99`；不同曲 → `< 0.10`（设计基线 1.0000 / 0.0008）；④ **H1** 两个静音文件 → `similarity == 0.0`（严禁 1.0）；⑤ **H2** 0.1 s 文件 → `fingerprint` 返回 `None`；⑥ **H3** 85% 段起点在 0.5 s 音频上被钳制到合法区间，不越界 | T01 |
| **T03** | `FingerprintCache` 读写 | `core/dedup.py` | ① 路径 `paths.cache_dir()/"dedup"`，键为含 `DEDUP_ALGO_VERSION` 的 sha1；② 二次 `fingerprint()` 命中缓存时**不启动 ffmpeg**（monkeypatch `subprocess.run` 计数 == 0）；③ `os.utime` 改 mtime → 重算；④ 手工改 `DEDUP_ALGO_VERSION` → 全部失效重算；⑤ 写入损坏 JSON 后调用不抛异常，返回重算结果 | T02 |
| **T04** | D1 档 + 比较节点构建 | `core/dedup.py` | ① `build_items` 按 `path.resolve().lower()` 聚合，3 条 `cue_track` 条目 → 1 个节点、`len(members)==3`；② D1 命中复制文件（`tmp/x.flac` 与 `tmp/x - Copy.flac`），`tier=="D1"`、`confidence==0.99`；③ 同尺寸不同内容**不命中**；④ 组内 `key` 两两不同（R6）；⑤ 未 import `ui`（`ast` 扫描 import 断言） | T01 |
| **T05** | D4 档（`base_stem`）+ D3 档 | `core/dedup.py` | ① `test_base_stem`：`base_stem("Song - Copy") == base_stem("Song")`；`base_stem("Song (2)")`、`base_stem("Song_copy3")`、`base_stem("Song [1]")` 均归 `"Song"`；② **`base_stem("01 序曲") != base_stem("02 序曲")`**（假阳性回归）；③ `base_stem("Copy")` 回退原值 `"Copy"`（不得为空）；④ D3 需标题**且**歌手同时非空、`|Δdur| ≤ 3.0` 才成组，空标题不成组；⑤ D4 `include_suspect=False` 时不出现在 `groups` | T04 |
| **T06** | D2 档 + R1–R6 组合 | `core/dedup.py` | ① 贪心完全连通子图：`A~B=0.95, B~C=0.95, A~C=0.80`、阈值 0.92 → 输出 `{A,B}` 而非 `{A,B,C}`；② `S ∈ [0.80, 0.92)` **不降级 D3**，直接丢弃；③ R2：已进 D1 组的节点不新建 D3/D4 组；④ R3：3 份同字节 FLAC + 1 份同源 MP3 → 单组 `tier=="D1"`、`mixed=={"D1":3,"D2":1}`；⑤ R5：整轨容器与其自身分轨不同组，不同 path 的分轨可成组；⑥ `cross_format=False` 时跨格式不成组；⑦ 置信度映射 `S==thr → 0.85`、`S==1.0 → 0.98` | T05, T03 |
| **T07** | `keep_index` + `validate_selection` + CSV | `core/dedup.py` | ① 7 项字典序：24bit/96k FLAC 胜 16bit/44.1k；同为有损时 320k 胜 128k；时长差 0.3 s 内视为平手继续比下一项；路径浅者胜；mtime 早者胜；② `rule="quality"/"space"/"path"` 三预设分别改变首选，`space` 下 128k MP3 胜 FLAC；③ 组内全勾选 → `validate_selection` 返回「每组必须至少保留一个文件」；④ 保留项被勾选 → 同样报错；⑤ `export_groups_csv` 文件首 3 字节为 `EF BB BF`（utf-8-sig），表头 11 列与 §4.3 一致 | T06 |
| **T08** | `DedupDialog` | `ui/dedup.py` | ① `QT_QPA_PLATFORM=offscreen` 下可构造，左树节点数 == `len(groups)`，行首色标与 §8.1 一致；② 点击另一行「保留」→ 原保留自动取消（单选语义）；③ D1/D2 组非保留项默认勾选、D3 默认不勾选、D4 需 `include_suspect`；④ 全勾选后「执行清理」禁用并显示 `dedup_must_keep_one`；⑤ 选「彻底删除」前 `confirm_check` 未勾 → 按钮禁用（照搬 `CleanupDialog._refresh_buttons`）；⑥ 对比表 13 列用 `cleanup._make_table(headers, widths)` | T07 |
| **T09** | `DedupScanWorker` | `ui/worker.py` | ① 范式照抄 `AuthenticityWorker`（QThread + `ThreadPoolExecutor` + `as_completed` + `isInterruptionRequested`）；② 20 个假节点跑完：`phaseChanged` 至少 4 次且首尾为「阶段 1/4」「阶段 4/4」，`progressChanged` 末次 `(20, 20)`；③ `cancel()` 后 `finishedAll` **仍发出**且 `result.cancelled is True`、`result.groups` 非空（不丢弃已完成）；④ 单个文件解码异常不中断整批（`unreadable` 计数 +1）；⑤ `groups` 为 0 时也发 `finishedAll` | T06 |
| **T10** | 主窗口接入与清理执行 | `ui/main_window.py` | ① 工具栏 `/` 冒烟：按钮 `text == tr("dedup")`、`objectName=="primary"`、位于 `btn_auth` 左侧；② 更多菜单含「一键去重…」，命令面板含 `Ctrl+Shift+U`；③ 扫描中 `btn_dedup` 禁用，点「停止」→ `worker.cancel()` 被调用且日志出现「一键去重」；④ 清理后 `model.rowCount()` 减少且 `stale` 判定用 `not t.path.exists()`；⑤ 回收站不可用时回退隔离区并记 WARNING（复用 `run_cleanup` 已有分支）；⑥ CUE 多分轨只调用一次清理 API；⑦ 无曲目时弹「请先添加音频文件或文件夹」 | T08, T09 |
| **T11** | 配置 + 设置面板 + i18n | `core/config.py`、`ui/settings_panel.py`、`ui/i18n.py` | ① 读入不含 dedup 字段的旧 `config.json` → 6 个字段取默认值且不抛；② 手改 `dedup_similarity_threshold: 3.0` → 读回 `0.995`；`0.1` → `0.80`；`dedup_keep_rule: "xxx"` → `"quality"`；③ `to_dict()` 自动含 6 个新键（`asdict` 生效，无需改 `to_dict`）；④ 设置面板三档预设 `宽松/标准/严格` 写入 0.88/0.92/0.96；⑤「扫描与过滤」页新增卡片可折叠，`apply_to()` 回写 6 字段；⑥ 8 个语言 `_TRANSLATIONS` 均含全部 `dedup_*` key（缺一即 fail） | T07 |
| **T12** | `tests/test_dedup.py` 真实样本套件 | `tests/test_dedup.py` | ① `make_samples.py` 的 `make_flac/make_mp3` 是**假音频（音频帧全零）**，**禁止用于 D2**；用 `numpy` 合成正弦 + `ffmpeg` 现场转码造真样本，`ffmpeg` 缺失则 `pytest.skip`；② 覆盖 `test_base_stem_*`（含 `Song - Copy` 命中、`01/02 序曲` 不命中、`Copy` 回退）、`test_d2_transcode_hit`、`test_d2_silence_zero`、`test_fingerprint_too_short_none`、`test_d1_copy_hit`、`test_keep_index_*`、`test_validate_selection_*`、`test_cue_aggregation`、`test_no_cross_path_group`；③ 全套 `pytest -q` 绿，且现有用例零回归；④ 断言不依赖具体浮点尾数（`>=`/`<=` 阈值） | T06, T07 |

---

## 10. 风险与权衡

| # | 风险 | 影响 | 处置 / 权衡 |
| --- | --- | --- | --- |
| R1 | **静音文件「空 == 空」** | 两首静音/解码失败文件若落到 `similarity==1.0`，会批量误删 | **已固化为 H1**：零能量帧/段全排除，有效段为 0 时返回 `0.0`；`decode_mono` 样本 `< N_FFT` 返回 `None`（H2）。T02/T12 用两条静音用例守护 |
| R2 | **ffmpeg 不在 PATH** | 硬编码 `"ffmpeg"` 必 `FileNotFoundError`，整个 D2 崩塌 | 统一 `authenticity.find_ffmpeg()` 绝对路径；`find_ffmpeg()` 返回 `None` 时降级 D1+D3+D4 并 UI 显式提示，不静默 |
| R3 | **0.3 s 时长平手用 0.30 s 网格量化近似** | 跨网格边界的 0.28 s 差会被误判为「不平手」，越过第 4 项 | 单次偏差 ≤ 0.15 s，远小于编码器补零量级（实测 < 0.1 s）。改为组内两两比较需放弃「纯函数 `keep_index`」的可测性，代价更大。**设计基线，待验证**：若 QA 报出真实误判，再引入 `pick_keeper` 组内预扫 |
| R4 | **D2 聚类的传递误判**（A≈B、B≈C、A≠C） | 三人以上组误删 | 贪心完全连通子图（每个新成员须与团内**全体** S ≥ 阈值），已固化 R1。代价：边缘成员单独成小团、组数变多——宁多组不误删 |
| R5 | **chroma 对翻唱/采样 loop 无免疫力** | 同调不同曲理论上可命中（PRD 标注 D2 上限 0.98 而非 0.99） | 叠加时长门（`max(2.0, 1%)`）+ 三段中位数 + 完全连通子图三重压制；UI 提供 10 s 试听与频谱对照供人工复核。本期明确不承诺 P2-1 模糊聚类 |
| R6 | **D4 高假阳性** | 「01 序曲 / 02 序曲」误判 | 已改用 `base_stem` 精确基干相等（原 `SequenceMatcher≥0.90` 方案实测漏报 0.778、误报 0.875，已证伪）；D4 默认隐藏且不勾选，`include_suspect` 才展示 |
| R7 | **扫描耗时**（1000 首 × 3 段 × 20 s 解码） | 首次可能数分钟 | 指纹缓存 + 线程池 `max(2, concurrency)`；QThread 不冻结 UI；`stop()` 可中断且已完成分组不丢弃。二次扫描目标 ≤ 15 s（不承诺，P2-2） |
| R8 | **CUE 分轨共享容器文件** | 同一 `.flac` 被 12 条分轨引用，逐条清理会重复操作同一 path | 节点按 `path.resolve().lower()` 聚合（R5/R6），清理前再按 path 去重一次；整轨与其自身分轨同节点，永不互为重复 |
| R9 | **缓存随算法演进污染** | 旧指纹被新参数误用 → 相似度全错 | 缓存键含 `DEDUP_ALGO_VERSION`，参数变更必须 +1（§8.4 强制约定）；`seg_seconds` 不匹配同样失效 |
| R10 | **改动 `health.py` 波及 v1.8.2** | 已有体检/查重行为回归 | **`core/health.py` 一行不改**，仅 `import _quick_digest / _normal`（纯函数、无状态）。T04 用 `ast` 扫描断言 core 不 import ui |
| R11 | **工作线程与清理的竞态** | 扫描中执行清理 → 移动正在读的文件 | `run_dedup` 前置检查其他 worker 运行则提示；清理只在 `finishedAll` 之后的对话框里进行；播放中文件跳过并记失败 |
