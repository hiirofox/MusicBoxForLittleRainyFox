# scorevid — 乐谱 × 音频 同步滚动视频生成器

把一个 MusicXML 乐谱排成**一条不断行的长五线谱**，在拍点上打"时间轴数字"（这个拍在音频里的时刻），
然后生成一个 **4:3、黑底白谱、从右往左平滑滚动** 的视频，并把音频混进去。

![预览](examples/preview.png)

（预览图：上半部分是乐谱播放区，中轴线左边是"已经播放过"的灰色，右边是还没播放的白色。）

---

## 1. 安装

需要 **Python 3.10+**（Windows / macOS / Linux 都可以）。

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
```

依赖只有 5 个：

| 包 | 用途 |
|---|---|
| `verovio` | MusicXML → 专业排版的长条 SVG（自带 Bravura 字形，不需要另装 LilyPond） |
| `resvg-py` | 把 SVG 矢量图栅格化成像素（Rust 实现，快且清晰） |
| `numpy` / `pillow` | 帧合成、亚像素平移 |
| `imageio-ffmpeg` | 自带 ffmpeg 可执行文件，负责 H.264 + AAC 封装（**不用单独安装 ffmpeg**） |
| `mutagen` | 读取 mp3 时长（wav 用标准库） |

> 不需要 LilyPond，不需要 MuseScore，不需要系统 ffmpeg。

## 2. 快速开始

```bash
# 生成演示乐谱 + 演示音频 + 演示工程（第一次用建议跑一下）
python examples/make_demo.py

# 打开图形界面
python main.py
# Windows 也可以直接双击 run.bat（会自动使用 .venv 里的 Python）
```

在界面里：

1. **文件 → 打开工程 → `examples/demo.svproj`**（或者自己导入 MusicXML / 音频）
2. 在五线谱上点一个拍点 → 在右下角输入时间（`6:45.365`）→ 回车。回车后会自动跳到下一拍，方便连续打轴。
   长曲子可以直接用工具栏的"跳转：第 126 小节 第 3 拍"定位，左右方向键可以逐拍移动。
3. F5 检查（时间必须严格递增、在 0 到音频时长之间）。
4. **生成 → 导出视频**。

命令行也能用：

```bash
python -m scorevid check   examples/demo.svproj          # 校验 + 打印每段速度
python -m scorevid beats   examples/demo.musicxml        # 列出全部拍点
python -m scorevid preview examples/demo.svproj -t 12 -o frame.png
python -m scorevid render  examples/demo.svproj -o demo.mp4            # 有声
python -m scorevid render  examples/demo.svproj -o demo.mp4 --silent   # 无声
python -m scorevid render  examples/demo.svproj -o clip.mp4 --start 12 --end 30
```

常用参数：`--width/--height`（默认 1440×1080，必须 4:3）、`--fps`（默认 30）、
`--portion 0.6`（乐谱区占上方 3/5，默认 0.5）、`--staff-space 55`（五线谱线距像素）。

## 3. 时间轴数字的规则

* 输入格式：`6:45.365`、`6:45`、`405.365`、`1:02:03.5`，内部精度到毫秒。
* 拍点定义：**每小节有"拍号分子"个拍点**。6/8 拍 = 每小节 6 个；3/4 拍 = 3 个。
  曲子中途变拍号会自动跟着变（每个小节按它自己的拍号切分）。
* 每个锚点必须满足：
  * `0 ≤ 时间 ≤ 音频时长`；
  * 沿乐谱顺序，后面的时间**严格大于**前面的时间。
* 违反时：打轴的瞬间弹窗警告，锚点在列表里标红，并且**导出会被拒绝**（不是只警告）。
* 只在拍点上打轴（不支持"第 3 拍的后半拍"）。

## 4. 核心算法

### 4.1 锚点之间：平均速度

需求 (b)：两个锚点之间，拍点在时间上均匀分布。

```
第 247 小节第 1 拍 = 5:36，第 463 小节第 2 拍 = 7:45
   → 共 (463-247)*3 + 1 = 648 拍，129 秒
   → 平均 5.0233 拍/秒
```

软件把这两个锚点之间的**每一个拍点**都变成一个节点：

```
t_i = t_a + (i - beat_a) * (t_b - t_a) / (beat_b - beat_a)
```

### 4.2 拍与拍之间：视觉疏密自动适配

需求 (c)：拍与拍在谱面上的**横向距离**并不相同（11 连音那一拍会被排得很宽）。

每个节点还带着它由 Verovio 排版得到的**真实横坐标** `x_i`。于是问题变成：
在"时间-位置"平面上有几百个点 `(t_i, x_i)`，求一条曲线 `x(t)`，要求

* 精确经过每个点（→ 锚点绝对同步）；
* 单调递增（→ 永不倒着滚）；
* C¹ 连续（→ 速度没有折角，观感平滑）；
* 不超调（→ 不会因为插值在某一拍突然冲过头）。

用的是 **Fritsch–Carlson 单调三次 Hermite 插值**（`scorevid/motion.py`）。
它正好满足上面四条：每个节点处的切线取相邻割线的调和/算术平均，
再做单调性钳制，得到的就是"平滑但不会过冲"的速度曲线。

实际效果：一拍很宽（11 连音）时，滚动会平滑地加速通过这一拍；
遇到密集的 32 分音符也不会出现忽快忽慢的抖动。

### 4.3 视频里的位置

* 播放区是画面上方 `staff_portion`（1/2 或 3/5）的矩形；"当前时间"固定在该矩形的**水平中央**。
* 第 t 帧：把长条谱面整体平移到 `x = x(t) - 播放区宽度/2`。
* 亚像素平移：相邻两列做线性插值，避免 1px 的整数跳动（这是"平滑"最容易被忽略的一环）。
* 中轴线左侧乘灰色、右侧乘白色，中间 3px 渐变。

整条谱面事先被光栅化成"墨迹强度图"，按 2048px 的 tile 懒渲染 + LRU 缓存，
所以 20 万像素宽的谱面也不会一次性吃掉内存；每帧只做一个窗口的乘法。

### 4.4 排版坐标是怎么来的

Verovio 输出的 SVG 里，每个小节是 `<g class="measure">`，每个符头是
`<g class="notehead"><use transform="translate(x, y)">`。软件：

1. 用 `breaks: none` + 超大 `pageWidth` 让**全曲排在同一行**；
2. 从每个小节的五线谱线读出小节左右边界；
3. 按文档顺序把"音符/休止符"和解析出来的 MusicXML 事件一一对应，得到 `时值位置 → 横坐标`；
4. 拍点位置用分段线性插值（一个全音符跨 4 拍时，4 个拍点平均分布在这个音符的宽度里）；
5. 对不上时自动退化为"按拍点均匀分布"，并在警告里说明是哪一小节。

## 5. 关于 LilyPond 的决定

> 你的疑问：LilyPond 排版更好看，但它和 PDF 容不容易嵌进这个软件？

**结论：这一版不用 LilyPond，用 Verovio。** 理由：

| | LilyPond | Verovio（本软件） |
|---|---|---|
| 输出 | PDF（也可用 cairo 后端出 SVG/PNG） | **SVG**，每个音符都是带 id 和坐标的元素 |
| 拿"第 N 小节第 K 拍"的横坐标 | 要写 Scheme 钩子挂到 `NonMusicalPaperColumn` 的 `after-line-breaking` 上，再自己换算成点/像素；换版本容易坏 | 直接读 `transform="translate(x,y)"`，稳定 |
| 一条不断行的超长谱 | 要设一个巨大的 `line-width`，并且要自己处理分页 | `breaks: none` 一行搞定 |
| 安装 | 约 200MB 的独立程序，不能 `pip install` | `pip install verovio`，5.9MB |
| 排版质量 | 业界标杆 | 同一套 SMuFL/Bravura 字形，专业级，滚动视频里肉眼几乎无差 |

关键不是"PDF 能不能嵌"（能：PyMuPDF 可以先栅格化成位图再合成），
而是**"拍点坐标"**：视频同步要求的是"这个拍点在这一帧的哪一个像素"，
LilyPond 并不直接给你这个信息，必须靠内部 grob 钩子，而且是对排版引擎私有 API 的依赖。
Verovio 的 SVG 本身就是"带坐标的排版结果"，这在架构上干净得多。

另外，代码里排版和视频是解耦的：`NotationLayout` 只承诺
"一条 SVG + 每个拍点的横坐标 + 裁剪框"。
将来如果真想要 LilyPond 的字形，可以写一个 `LilyPondRenderer` 产出同样的
`NotationLayout`，视频模块一行都不用改（剩下的工作主要是那个 Scheme 钩子
和 PDF→位图的栅格化）。

## 6. 模块结构

```
scorevid/
  musicxml.py     MusicXML -> Score/Measure/NoteEvent（自己写的小解析器，精确控制"拍"）
  timeutil.py     6:45.365 <-> 405.365
  timeline.py     锚点、区间速度、全部校验（范围/严格递增/重复拍点/速度警告）
  motion.py       拍点节点 + Fritsch–Carlson 单调三次插值 -> x(t)、v(t)
  render.py       Verovio 排版 + SVG 解析 + 拍点横坐标 + tile 栅格化（StripRaster）
  render_video.py 帧合成（黑底/白谱/灰谱/中轴）+ ffmpeg 管道
  audio.py        音频时长（wav 标准库 / ffmpeg / mutagen）
  pipeline.py     "工程 -> 可渲染对象" 的唯一入口（GUI 和 CLI 共用）
  project.py      .svproj 工程文件（JSON）
  cli.py          命令行
  gui.py          Tkinter 界面
tests/            23 个单元测试（含真实 Verovio 排版的回归测试）
examples/         演示曲、演示音频、演示工程、生成脚本
```

数据流：

```
MusicXML ──musicxml──> Score ──render──> NotationLayout(SVG + beat_x)
                                              │
音频 ──audio──> duration                      ├─> StripRaster(像素)
                                              │
时间轴锚点 ──timeline(校验)──> motion.build_motion ──> x(t)
                                              │
                                     render_video ──> mp4
```

时间轴、速度曲线、校验都可以脱离界面和视频单独测试（`tests/test_core.py` 就是这么做的）。

## 7. 工程文件（.svproj）

就是 JSON：

```json
{
  "version": 1,
  "score": "demo.musicxml",
  "audio": "demo.wav",
  "audio_duration": 43.5,
  "anchors": [{"beat": 0, "time": 0.35}, {"beat": 8, "time": 4.35}],
  "start_mode": "extrapolate",
  "end_mode": "extrapolate",
  "reference_part": 0,
  "video": {"width": 1440, "height": 1080, "fps": 30, "staff_portion": 0.5}
}
```

* `beat` 是**全局拍点序号**（从小节 1 第 1 拍开始数），不是"第 N 小节第 K 拍"，这样重排后也稳定。
* 文件路径相对于工程文件保存，整个文件夹可以拷走。

## 8. 已知限制 / 以后可以加

* **反复记号不展开**：目前按谱面顺序线性读取。如果录音把反复弹了，就在反复后的段落上补锚点即可
  （或者以后加"展开反复"选项）。
* **多声部 / 大谱表**：会完整排版所有声部；拍点取自参考声部的节奏。
  如果某小节"音符与坐标对不上"，会自动退化为均匀分布（见 `layout.warnings`）。
* **界面里不能试听音频**（打轴时请用外部播放器看时间码）。这是下一步最值得加的功能：
  用 `sounddevice` 播放 + 空格键打轴。
* 全曲必须能排在 Verovio 的一"行"里；几千小节的极端长度可能会很慢/超宽。
* 导出视频时画面是逐帧渲染的：1080p/30fps 大约每 1 秒成片需要 1~2 秒 CPU（本机 1440×1080、43 秒的演示曲约 45 秒完成）。

## 9. 测试

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

* `tests/test_core.py`：MusicXML 解析（6/8 的 6 个拍点、和弦、多声部 backup）、
  时间格式、时间轴校验（非递增、越界、重复）、速度曲线（精确命中锚点、单调、C¹、开头外推）。
* `tests/test_video.py`：帧合成（4:3、下半黑、中轴左灰右白、滚动方向、亚像素）、
  以及一个真实 Verovio 排版的回归测试（没有安装 verovio 时自动跳过）。

更深一层的实现说明（每个模块在做什么、坐标系、算法推导、LilyPond 方案与坑、
常见改动的落点）见 **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**。
