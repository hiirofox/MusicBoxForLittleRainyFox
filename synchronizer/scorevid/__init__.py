"""scorevid - 乐谱 / 音频同步长条滚动视频生成器.

模块划分（互相解耦，可单独测试）：

    musicxml -> 乐谱模型（小节 / 拍点 / 音符事件）
    render   -> 把乐谱模型交给 Verovio 排版，得到一条超长五线谱 + 每个拍点的像素横坐标
    timeline -> 时间轴锚点（某个拍点 = 某个时刻）的校验
    motion   -> 锚点之间计算平滑、单调、精确命中锚点的播放曲线 x(t)
    audio    -> 读取音频时长
    video    -> 按 x(t) 逐帧合成画面，并混入音频输出 mp4
    project  -> 工程文件（.svproj）保存 / 读取
    gui      -> Tkinter 可视化编辑器
"""

__version__ = "0.1.0"
