# 架构与技术说明

这份文档面向"要改这个软件的人"：每个模块在做什么、为什么这么做、
用了哪些技术、以及常见改动的落点。四块核心功能在第 3~6 节。

---

## 1. 全局图景

```
                 ┌──────────────┐
  MusicXML ─────►│ musicxml.py  │──► Score（小节 / 拍号 / 拍点 / 音符事件）
                 └──────────────┘
                        │
                        │ 把原始 XML 交给 Verovio 排版
                        ▼
                 ┌──────────────┐
                 │  render.py   │──► NotationLayout
                 │  Verovio     │      · 一条超长 SVG（可裁可平铺）
                 │  + resvg     │      · 每个拍点的横坐标 beat_x
                 └──────────────┘      · 裁剪框 crop
                        │
                        ▼
                 StripRaster（按 tile 懒栅格化的"墨迹"图）

  音频 ──audio.py──► 时长 ──┐
                            ├──► Timeline（锚点 + 校验）
  界面/文件 ──► anchors ────┘          │
                                       ▼
                              motion.build_motion
                                       │
                                       ▼
                              MotionMap: x(t), v(t)
                                       │
  VideoConfig ─────────────────────────┤
                                       ▼
                              render_video.FrameComposer
                                       │  逐帧 RGB
                                       ▼
                                  ffmpeg 管道
                                       │
                                       ▼
                                    out.mp4
```

两个入口共用同一条流水线：

* `scorevid/pipeline.py::prepare()` —— 把 `Project` 编译成 `Prepared`
  （`score / layout / strip / motion / timeline / cfg / duration`）；
* GUI（`gui.py`）和 CLI（`cli.py`）都只调用 `pipeline`，不自己拼装。

这样做的好处：时间轴/速度/渲染的 bug 可以脱离界面复现（`tests/` 就是这么写的）。

---

## 2. 四套坐标单位（最容易踩坑的地方）

改代码前务必分清这四个横坐标：

| 名称 | 单位 | 出现在哪 | 换算 |
|---|---|---|---|
| **四分音符数**（quarter） | 1 = 一个四分音符 | `Score`、`Measure.onset/length`、`NoteEvent.onset_in_measure` | — |
| **内容单位**（content unit） | Verovio SVG 的内部坐标 | `layout.beat_x`、`layout.crop`、`layout.staff_space` | 1 个五线谱间距 ≈ 180（由 `_staff_space()` 实测，不写死） |
| **条带像素**（strip px） | 输出视频里的像素 | `StripRaster.width/height`、`StripRaster.beat_x()` | `px = content * (px_per_space / staff_space)` |
| **画面像素**（screen px） | 最终帧坐标 | `FrameComposer` | `screen_x = strip_x - (x(t) - W/2)` |

`strip_length`（运动曲线的定义域）就是条带像素宽度。

---

## 3. 功能一：MusicXML 解析与"拍点"

### 3.1 MusicXML 是什么

一个 XML 格式的乐谱交换标准，层级是
`<score-partwise> → <part> → <measure> → <note>`。

关键点：

* `<attributes><divisions>N</divisions>`：**每四分音符 N 个 tick**。所有 `<duration>` 都是 tick 数，
  所以"时值 = duration / divisions"（单位：四分音符）。中途可以改 divisions。
* 多声部用 `<backup>` / `<forward>` 在时间线上前后移动（不是嵌套结构）。解析时维护一个游标
  `cursor`（四分音符），遇到 backup 就减、forward 就加、普通音符就在 `cursor` 处放下并推进。
* `<chord/>` 表示"和上一个音同时发声"，所以不推进游标，只把音高合并进上一个事件。
* `<grace/>` 时值 0；`print-object="no"` 是隐藏音符；`<cue>` 是提示音（不占时间）。
* 复拍子可能写成 `3+3/8` 这种 `<beats>` 字符串，要按加号求和。

### 3.2 本项目的拍点定义

需求明确要求"6/8 拍每小节 6 个拍点"，所以：

```
拍点长度 = 4 / 拍号分母（四分音符）
每小节拍点数 = floor(小节长度 / 拍点长度)
```

* 4/4 → 每拍 1 个四分音符，4 个拍点；
* 6/8 → 每拍 0.5 个四分音符（八分音符），6 个拍点；
* 3/4 → 3 个；2/2 → 2 个（二分音符为一拍）。

实现：`Measure.beat_count` / `TimeSignature.beat_length`。

> 注意：这是"记谱拍"，不是"指挥拍"。6/8 在音乐上通常是 2 大拍（附点二分），
> 如果你以后想改成复合拍的"大拍"，只需要改 `beat_count` 的算法，
> 其他模块（锚点、速度曲线、视频）全部以"全局拍点序号"为唯一索引，不用动。

### 3.3 全局拍点索引

`Score._rebuild()` 预先算好：

* `_beat_offsets[i]` = 第 i 小节第 1 拍是全局第几拍；
* `_beat_onsets[g]` = 第 g 拍在曲子里的"四分音符位置"。

锚点里存的是**全局拍点序号**（不是"第几小节第几拍"）。原因：

* 稳定：小节号可能是 `12a`、`X1` 这种字符串，而且以后如果加"展开反复"，小节数量会变；
* 快：二分查找 `beat_location(g) -> (小节下标, 小节内第几拍)`，界面显示用。

### 3.4 小节长度/弱起的判定

* 有 `implicit="yes"`（弱起小节）→ 用实际内容长度；
* 第一小节内容明显短于拍号 → 当作弱起，用内容长度；
* 其余情况用拍号理论长度（`beats * 4 / beat_type`）；
* 内容**超出**拍号（散板、写法不规范）→ 用内容长度。

这个判定只影响"这一小节有几个拍点"，不影响音频。

---

## 4. 功能二：把谱面投射到屏幕上（编辑界面）

### 4.1 Verovio 是什么，为什么用它

Verovio 是一个 C++ 的**排版引擎**（出自 MEI/RISM 生态，网页版乐谱库大量使用它）：

* 输入：MEI / MusicXML / ABC / Humdrum；
* 输出：SVG（矢量图）、MIDI、时间映射；
* 字形：SMuFL 标准字体（Bravura），输出的 SVG 里**每个音符的轮廓都是路径**，
  不依赖系统字体。

它和 LilyPond 是同类（都是"给结构化乐谱做专业排版"），但 Verovio 的输出是
"带元素 id 和坐标的 SVG"，这对我们至关重要（见 4.2）。

我们的调用（`render.py::_run_verovio`）：

```python
tk = verovio.toolkit(False)               # False = 先不要初始化字体
tk.setResourcePath(<verovio 包内的 data 目录>)
tk.setOptions({
    "breaks": "none",      # 全曲排在同一行（关键）
    "header": "none", "footer": "none",
    "pageWidth": ...,      # 足够宽，避免它换行
    "pageHeight": ...,
    "condense": "none",    # 不要合并休止符，保持和原谱一致
    "svgViewBox": "true",  # 输出带 viewBox 的 SVG（我们靠它算裁剪）
})
tk.loadData(xml)
svg = tk.renderToSVG(1)
```

> 注意 `tk(False)` + 显式 `setResourcePath`：Verovio 的"默认资源路径"在**子线程**里会退回
> 编译时的临时路径，导致字体加载失败。GUI 的排版跑在后台线程，所以这里必须显式设置。

### 4.2 SVG 的结构与"拍点横坐标"的提取

Verovio 输出大致是：

```xml
<svg viewBox="0 0 7365 180">                     <!-- 外层：页面 -->
  <defs><g id="E0A4-xxx"><path .../></g></defs>   <!-- 字形轮廓，只定义一次 -->
  <svg class="definition-scale" viewBox="0 0 73650 1800">  <!-- 内层：内容坐标系 -->
    <g class="system">
      <g id="..." class="measure">
        <g class="staff">
          <path d="M1285 540 L5450 540" stroke-width="13"/>   <!-- 五线谱线 -->
          ...
          <g class="layer">
            <g id="..." class="note">
              <g class="notehead"><use xlink:href="#E0A4-xxx"
                    transform="translate(1923, 1170) scale(0.72,0.72)"/></g>
              <g class="stem"><path d="M2140 1412 L2140 540"/></g>
            </g>
          </g>
        </g>
        <g id="..." class="barLine"><path d="M5450 540 L5450 1260"/></g>
      </g>
    </g>
  </svg>
</svg>
```

* 外层 viewBox 单位 = 内层 / 10（比例由 `scale`/`unit` 决定，我们不做假设，
  一律用内层 `definition-scale` 的 viewBox 作为"内容单位"）；
* **五线谱线**是 `stroke-width="13"` 的水平 path → 它们的 x 范围就是小节左右边界，
  y 间距就是"五线谱间距"（`staff_space`，实测得到，不写死 180）；
* **符头**是 `<g class="notehead">` 里的第一个 `<use transform="translate(x,y)">`，
  x 就是该音符的横坐标；
* 休止符同理，只是 class 是 `rest`。

于是每个小节的算法（`_measure_beat_x`）：

1. 从模型里取出这一小节所有"事件"（按 XML 文档顺序，和弦按音高个数展开）；
2. 从 SVG 里按文档顺序取出所有符头/休止符的 x；
3. 数量一致 → 一一配对，得到 `(onset, x)` 列表；
4. 数量不一致 → 退化为"排序后配对"，再不行就"按拍点均匀摊开"，并写一条警告；
5. 同一 onset（不同声部/和弦）取最左的 x；
6. 用**分段线性插值**把这些点连起来，求每个拍点的 x：
   * 小节开头（onset=0）如果有音符，就用音符的 x（这样谱号/拍号占的空间留在"第 1 拍之前"）；
   * 小节末尾用五线谱线右端；
   * 一个全音符跨 4 拍时，4 个拍点就均匀分布在这个音符的宽度里。

> 为什么用正则解析 SVG 而不是 XML DOM？一个 500 小节的 SVG 有 1~2MB、几万个节点，
> 用 `re` 快一个数量级，而且我们只关心三种固定模式。代价是**依赖 Verovio 的输出格式**：
> 升级 Verovio 大版本后如果标签变了，需要同步改 `_MEASURE_RE / _STAFF_LINE_RE /
> _NOTEHEAD_RE / _REST_RE` 这几个正则（都在 `render.py` 顶部）。

### 4.3 裁剪：把"页面"变成"条带"

Verovio 输出的页面上下有大量留白（谱号、歌词、力度记号的位置）。`build_layout()`：

1. 以第一小节左边界 - 0.25 间距为左端，最后一小节右边界 + 0.5 间距为右端；
2. 以 6px/间距 的低分辨率**探测**整条谱面，找到"有墨迹的行"的上下界（上下各留 0.25 间距）。
   低分辨率只会把边界撑大一点，不会漏掉内容（实测 4/6/12/24 px 间距下边界单调收敛）；
3. 用 `_rebase()` 把 SVG 的根节点和内层 `definition-scale` 的 `viewBox` 都改成裁剪框，
   并设置 `preserveAspectRatio="none"`（保证后面按像素精确拉伸，不出现黑边）。

### 4.4 栅格化与平铺（StripRaster）

**为什么需要栅格化**：视频的每一帧是位图，SVG 每帧都重新渲染太慢，所以整条谱面只
"光栅化一次"（准确地说是按需分块），之后每帧只做"取窗口 + 乘法"。

**用什么**：`resvg-py`（Rust 写的 SVG 渲染器，pip 可装，不依赖浏览器/cairo）。
`svg_to_bytes(svg, ...)` → PNG。因为 SVG 是"黑字 + 透明背景"，
**PNG 的 alpha 通道正好就是"墨迹覆盖率"**（0~255 的抗锯齿蒙版），
所以后面只需要一张单通道图。

**为什么要平铺**：一条 500 小节的谱面约 16 万像素宽 × 450 高。
一次性渲染要 70MB（单通道）/ 300MB（RGBA），还要考虑 resvg 的尺寸限制。
做法（`StripRaster`）：

* 每块 **2048px 宽**，只渲染当前画面需要的两块；
* `OrderedDict` 做 **LRU 缓存**（默认 10 块，约 2MB/块）；
* 渲染某块时，把根节点的 `viewBox` 改成这一块的范围、`width/height` 改成目标像素，
  再交给 resvg；
* 取窗口时把重叠部分拷进缓冲区，再按小数部分做**亚像素插值**。

### 4.5 亚像素平移（平滑的关键之一）

视频里谱面每秒移动几百像素，30fps 下每帧移动几个像素。如果只按整数像素裁剪，
运动会出现"一格一格"的台阶感。`window(left, width)` 的做法：

```python
x0 = floor(left); frac = left - x0
buf = columns(x0, width + 1)                 # 多取一列
out = buf[:, :-1] * (1 - frac) + buf[:, 1:] * frac
```

即"相邻两列线性插值"。这是 2-tap 双线性，成本极低，肉眼足够平滑。
（若以后想要更锐利，可以换成 4-tap Catmull-Rom 或在更高分辨率渲染后下采样。）

### 4.6 编辑界面（Tkinter）

Tkinter = Python 标准库自带的 Tk GUI 工具包。

* **事件循环**：`root.mainloop()` 里不断取事件、调回调。所有界面操作必须在主线程。
* **Canvas**：一个可以放 `line/text/image` 等"图元"的画布。我们用它画：
  谱面条带（`create_image`，用 `PIL.ImageTk.PhotoImage` 显示 numpy 图）、
  每个拍点的刻度线、小节号、锚点小三角、选中拍点的黄线。
* **滚动/缩放**：`view_x` 是视口左端在条带里的像素坐标；横向滚动条和滚轮改它；
  缩放改 `px_per_space`（会让 `StripRaster` 重建，但 tile 是懒渲染，代价很小）。
* **点击选拍点**：把鼠标 x + `view_x` 换算成条带像素，二分查找最近的拍点。
* **后台任务**：`_run_task()` 起线程跑 `musicxml.load + build_layout`，
  结果放进 `queue.Queue`，主线程用 `root.after(80, poll)` 轮询。
  这是 Tk 的标准做法——**Tk 不是线程安全的**，子线程只能碰纯 Python 数据。

界面里的"打轴"流程（`commit_time`）：

1. `parse_time()` 解析 `6:45.365` → 405.365 秒；
2. 检查 `0 ≤ t ≤ 音频时长`；
3. `Timeline.add(beat, t)`（同一拍点会覆盖）；
4. 重新渲染列表、重算速度曲线、刷新校验信息；
5. 如果出现"非递增"错误 → 弹警告，并把该行标红（导出会被拒绝）；
6. 没错误 → 自动跳到下一拍，方便连续打轴。

### 4.7 如果一定要用 LilyPond：怎么做、坑在哪

**可行，但工程成本明显更高。** 大致路线：

1. **MusicXML → .ly**：用官方脚本 `musicxml2ly`（或自己从 `Score` 生成 `.ly`，
   后者更可控，因为你可以顺便把"拍点"信息写进去）。
2. **强制一行**：在 `\paper` 里给一个巨大的 `line-width`，`indent = 0`、
   `ragged-right = ##t`（否则 LilyPond 会把最后一行拉满或换行）；
   必要时用 `page-breaking = #ly:one-line-breaking` 之类的手段禁用分页。
3. **拿拍点坐标**（最难的一步）：LilyPond 不输出"第 K 拍在第几像素"，得写 Scheme 回调，例如：

   ```lilypond
   #(define (emit-x grob)
      (let* ((sys (ly:grob-system grob))
             (x   (ly:grob-relative-coordinate grob sys X))
             (sc  (ly:output-def-lookup (ly:grob-layout grob) 'output-scale)))
        (ly:message "POS ~a" (* x sc))))   ; 单位：pt

   \layout {
     \context {
       \Score
       \override NonMusicalPaperColumn.after-line-breaking = #emit-x
     }
   }
   ```

   用 `NonMusicalPaperColumn`（每个小节开头一个）或 `BarLine`（每个小节线一个）拿小节边界，
   再用 `NoteColumn`/`NoteHead` 拿小节内部的音符位置；顺序对应小节号和拍点。
4. **栅格化**：PDF 用 PyMuPDF（`page.get_pixmap(clip=...)` 可以分块渲染，避免 10 万像素宽的
   位图爆内存）；PDF 坐标原点在左下，需要 flip y；还要把 pt 换算成像素（`dpi/72`）。
5. **对齐**：小节边界的 x 有了，小节内部的拍点仍然要靠"音符位置 + 插值"（和现在一样）。

**主要弊端**（这也是我选 Verovio 的原因）：

| 问题 | 说明 |
|---|---|
| 没有公开的坐标 API | 只能依赖 grob 内部属性 + `after-line-breaking`，2.22 / 2.24 / 2.25 之间行为有差异，升级就可能坏 |
| 单位换算麻烦 | 内部单位是"五线谱间距"，还要乘 `output-scale` 得 pt，再乘 dpi/72 得像素 |
| 部署重 | LilyPond 是 ~200MB 的独立程序，不能 `pip install`，Windows 上还要处理 PATH；用户装不上就用不了 |
| 超长单行不常规 | `line-width` 巨大、分页禁用属于"非典型用法"，出问题时要读源码/邮件列表 |
| PDF 分块渲染 | 必须自己做 tile + clip，PyMuPDF 又是个 60MB 级依赖 |
| 混合方案不可行 | 不能"用 LilyPond 出图、Verovio 出坐标"——两家间距算法不同，坐标对不上 |

**结论**：LilyPond 的排版确实漂亮，但它把"好看的图"和"可用的坐标"分开了；
Verovio 的 SVG 天生两者都有。如果将来真要换，建议新增一个 `LilyPondRenderer`，
只要产出同样的 `NotationLayout`（`svg` + `crop` + `staff_space` + `beat_x`），
`render_video.py` 一行都不用改。

---

## 5. 功能三：自动计算滚动速度

### 5.1 问题重述

* 用户只给了若干个锚点：`第 247 小节第 1 拍 = 5:36`、`第 463 小节第 2 拍 = 7:45`；
* (b) 要求这两点之间"平均速度"恒定 → 648 拍 / 129 秒；
* (c) 但谱面上每一拍的**宽度**不同（11 连音那一拍很宽），所以"每秒滚多少像素"必须逐拍变化；
* (d) 而且变化要平滑，不能出现折角/抖动。

### 5.2 建模：把"时间"和"位置"都变成节点

`motion.build_motion()` 生成节点列表 `(t_i, x_i)`：

1. **锚点之间**：中间每个拍点 `t = t_a + (beat - beat_a) * (t_b - t_a) / (beat_b - beat_a)`，
   `x` 由排版给出；
2. **第一个锚点之前**：
   * 默认 `extrapolate`：用第一段的速度往前推（保证开头和第一段速度连续）；
   * `audio_start`：认为第 1 拍就在 0 秒（前奏期间谱面停在开头）；
3. **最后一个锚点之后**：同样外推，或 `audio_end`（最后一拍 = 音频结束）；
4. 所有节点按时间严格递增（否则抛 `MotionError`，这是需求里的"后续处理报错"）。

于是问题变成：给定一串点，求一条曲线 `x(t)`。

### 5.3 为什么是"单调三次 Hermite 插值"

候选方案对比：

| 方案 | 结果 |
|---|---|
| 分段线性 | 精确过点、单调，但**速度在节点处跳变**（折角），滚动看起来一顿一顿 |
| Catmull-Rom / 普通三次样条 | 光滑，但**会过冲**：在"慢-快-慢"的节点附近冲过头再倒回来（倒着滚） |
| 单调三次 Hermite（Fritsch–Carlson） | 精确过点、单调、C¹ 连续、不过冲 ✔ |

FC 的做法（`MonotoneCubic`）：

* 每个区间的割线斜率 `d_i = (y_{i+1}-y_i)/(x_{i+1}-x_i)`；
* 节点切线 `m_i` 先取相邻割线的平均；
* 若 `m_i/d_i` 与 `m_{i+1}/d_i` 构成的平方和 > 9，就把两个切线同时缩小到单位圆上
  （这保证曲线在区间内不越过端点的值）；
* 用三次 Hermite 基函数求值：

  ```
  h00 = 2s³-3s²+1, h10 = s³-2s²+s, h01 = -2s³+3s², h11 = s³-s²
  x(t) = h00*y_i + h10*h*m_i + h01*y_{i+1} + h11*h*m_{i+1}
  ```

* 导数 `x'(t)` 直接解析求（`slope()`），顺便可以给界面显示"当前速度"。

效果：一拍特别宽 → 切线自然变大 → 平滑加速通过；下一拍窄 → 平滑减速。
因为在每个拍点都有节点，所以**每个拍点被"按时"送到中轴线**，同时拍与拍之间
没有任何硬编码的速度突变。

### 5.4 边界与校验

`Timeline.validate()` 负责所有业务规则：

* 至少 2 个锚点；
* 时间在 `[0, 音频时长]`；
* 沿谱面顺序**严格递增**（等于也不行），错误信息会写出"前面的 X = 6:45.365，
  后面的 Y = 6:44.000"；
* 同一拍点重复；
* 速度警告（> 24 拍/秒 或 < 0.15 拍/秒）；
* 结尾空转警告。

`pipeline.prepare()` 会把这些 error 抛成 `ValidationError`，
GUI 的导出按钮 / CLI 的 render 都会先调用它，所以"后续处理报错"是强制的。

---

## 6. 功能四：渲染同步视频

### 6.1 帧合成（`FrameComposer`）

配置：`VideoConfig(width, height, fps, staff_portion)`，默认 1440×1080（4:3）、30fps、上 1/2。

每帧（时刻 `t = i / fps`）：

```
rect_h  = height * staff_portion          # 乐谱区高度（上 1/2 或 3/5）
cx      = motion.x(t)                     # 条带上的"当前时间"像素
left    = cx - width/2                    # 把中轴线放在画面中央
ink     = playfield.window(left, width)   # (h, W) 的 0~255 墨迹
tint    = 每列的 RGB：左半 (120,120,120)，右半 (245,245,245)，中间 3px 渐变
pixels  = ink/255 * tint                  # 逐像素乘法
```

* 背景纯黑，所以"没有墨的地方"天然是黑的；
* 墨迹是单通道的 alpha，乘上颜色就是"白谱/灰谱"；
* 谱面区垂直居中；超出部分裁掉；
* `ink` 是 `uint8`，乘法用 `np.clip(inkf[...,None] * tint, 0, 255, out=region)`，
  一块 540×1440×3 的区域，每帧只有几毫秒。

"已播放变灰"不需要两张图：它只是"屏幕上中轴线左边的列乘灰色"，
和内容滚动是独立的（所以谱面越过中线的一瞬间正好变灰）。

### 6.2 编码与封装（ffmpeg）

`render_video.render_video()` 直接开一个 ffmpeg 子进程，把**原始 RGB24 帧**从 stdin
喂进去：

```
ffmpeg -f rawvideo -pix_fmt rgb24 -s 1440x1080 -r 30 -i - \
       -ss 0 -i audio.mp3 \
       -c:v libx264 -preset medium -crf 18 -pix_fmt yuv420p \
       -c:a aac -b:a 192k -shortest -movflags +faststart out.mp4
```

技术点：

* **rawvideo 管道**：不落盘中间帧，省 IO；ffmpeg 边收边编码。
* **H.264 / libx264**：帧间压缩（I/P/B 帧），CRF 18 是"视觉无损"附近的质量；
  `yuv420p` 是最大兼容性的像素格式（浏览器/手机/剪辑软件都认）。
* **AAC**：音频编码；MP4 只是"容器"，把 H.264 视频流和 AAC 音频流装在一起。
* **`-ss` 在 `-i` 前**：输入 seek（快），所以导出的片段音频也对齐；
  `-shortest` 保证音视频长度一致。
* **`+faststart`**：把索引放到文件头，网页/微信可以直接边下边播。
* **取消**：`should_cancel()` 每帧检查，取消时 kill 进程并删掉半成品。

我们用的 ffmpeg 可执行文件来自 `imageio-ffmpeg` 包（wheel 里自带），
所以用户不需要自己装 ffmpeg。

### 6.3 音频时长（`audio.py`）

* wav：标准库 `wave` 直接算 `frames / rate`；
* mp3/其它：优先 `ffmpeg -i` 解析 stderr 里的 `Duration:`；
* 兜底：`mutagen` 读标签里的时长。

---

## 7. 工程文件与流水线

`.svproj` 就是 JSON（`project.py`）：

```json
{
  "version": 1,
  "score": "demo.musicxml",
  "audio": "demo.wav",
  "audio_duration": 43.5,
  "anchors": [{"beat": 0, "time": 0.35, "note": ""}],
  "start_mode": "extrapolate",
  "end_mode": "extrapolate",
  "reference_part": 0,
  "video": {"width": 1440, "height": 1080, "fps": 30, "staff_portion": 0.5}
}
```

* 路径尽量存相对路径（整个文件夹可以拷走）；
* `beat` 是全局拍点序号；
* `reference_part` 目前只影响解析哪个声部作为节奏参考（`musicxml.parse` 的入参）。

`pipeline.prepare(project, cfg, staff_space_px)` 的产出 `Prepared` 是运行时快照，
GUI 的预览和导出都复用它，避免"预览和成片不一致"。

---

## 8. 常见修改的落点

| 想改什么 | 改哪里 |
|---|---|
| 复合拍按"大拍"打轴（6/8 → 2 拍） | `Measure.beat_count` / `TimeSignature.beat_length` |
| 换排版引擎 | 新增一个渲染器，产出 `NotationLayout`（`svg/crop/staff_space/beat_x`）即可 |
| 换速度曲线的手感 | `MonotoneCubic`（切线策略）或 `build_motion` 的节点生成 |
| 视频加 HUD（小节号/时间码） | `FrameComposer.compose()` 里画，或渲染前叠一层 PIL |
| 加字幕/水印 | 同上，注意别破坏"中轴变灰"的语义 |
| 导出更快 | `pipeline` 里缓存 `NotationLayout`（SVG + beat_x）到 `.cache/`；或编码前预渲染所有 tile |
| 画面更清晰 | 提高 `px_per_space`；或在 2 倍分辨率渲染再下采样（成本约 4 倍） |
| 展开反复 | 在 `Score` 层复制小节并重新生成 MusicXML（最稳），或让 Verovio 展开（需验证版本支持） |
| 多声部按指定声部打轴 | 解析时只保留 `reference_part` 的事件参与"音符↔坐标"配对 |
| 试听 + 空格打轴 | 加 `sounddevice`（PortAudio）播放 + `pygame`/Tk 的按键时间戳，接 `Timeline.add` |
| 半拍/细分打轴 | `Anchor` 加 `subdivision` 字段，`beat_x` 在拍内插值（排版已经给出音符位置，足够） |

---

## 9. 性能现状（本机，1440×1080）

| 步骤 | 耗时 |
|---|---|
| MusicXML 解析（24 小节） | < 10ms |
| Verovio 排版（24 小节 / 480 小节） | 0.09s / 1.2s |
| 条带 tile 渲染（2048×450） | ~0.05 / 0.33s |
| 帧合成 | ~2ms / 帧 |
| 43.5s 成片（1305 帧） | ~45s |

---

## 10. 测试与调试

* `pytest -q`：23 个测试，覆盖解析、校验、插值、帧合成、真实排版；
* `python -m scorevid check 工程.svproj`：打印每个锚点区间的拍数/秒数/速度；
* `python -m scorevid preview 工程.svproj -t 12 -o f.png`：只出一帧，调画面最快的方式；
* `python -m scorevid render 工程.svproj --start 30 --end 34`：只渲染 4 秒，调同步/手感。
