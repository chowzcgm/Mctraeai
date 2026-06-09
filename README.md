# MCTraeAI

AI音乐过审系统——将 Suno/Udio 等 AI 生成的歌曲处理后，通过 SubmitHub AI Song Checker 检测。

## 原理

SubmitHub AI Song Checker 使用 Random Forest 模型从 21 个频谱特征维度（MFCC、频谱平坦度、峰谷对比度、频谱带宽、频谱滚降等）识别 AI 音频。AI 音频的频谱特征过于"完美"——谱峰尖锐、MFCC 时间变化过少、频率成分过于规则。MCTraeAI 通过一系列精心设计的信号处理步骤打乱这些特征维度，使检测器误判为人类录音。

### 核心处理管线

| 步骤 | 处理 | 说明 |
|------|------|------|
| analog_tape | 模拟磁带频谱 | 多频段谐波失真 + 频率响应染色 |
| spectral_comb | 梳状频谱滤波 | 在频谱上制造凹槽，破坏 AI 的完美峰值结构 |
| fullband_saturation | 全频段模拟饱和 | 填充过干净的噪声段 |
| pitch_shift | 微移调 | 改变整首歌曲的时频结构 |
| time_stretch | 微变速 | 时间拉伸 |
| noise_floor | 模拟底噪 | 添加真实的录音底噪特征 |
| mastering | 母带标准化 | -18dB 响度标准化 |

## 安装

### 环境要求

- Python 3.9+
- pip

### 安装依赖

```bash
pip install flask numpy scipy soundfile librosa
```

### 可选依赖（分轨处理）

分轨处理功能需要额外安装：

```bash
pip install pydub
```

## 运行

### 启动 Web 界面

```bash
python app.py
```

打开浏览器访问 `http://127.0.0.1:8088`，上传 WAV 文件即可处理。

### Windows 快捷启动

双击 `start_server.bat`。

### 静默后台运行 (Windows)

双击 `start_server_silent.bat` 或运行：

```bash
wscript start_bg.vbs
```

## 分轨处理

如果有歌曲的分轨文件（人声、鼓、贝斯、合成器等），可以使用分轨处理脚本：

```bash
python process_stems.py
```

编辑 `process_stems.py` 中的 `PLAN` 字典来调整各轨的处理强度。

## 项目结构

```
mctraeai/
├── app.py              # Flask Web 服务 + 全部音频处理函数
├── process_stems.py    # 分轨处理脚本
├── templates/
│   └── index.html      # Web 界面
├── engine/             # 预留引擎扩展
├── uploads/            # 上传文件临时目录
├── outputs/            # 处理后文件目录
├── start_server.bat    # Windows 启动脚本
└── start_bg.vbs        # 静默后台运行
```

## 免责声明

本工具仅供学习和研究使用。请勿用于欺诈或其他非法目的。使用本工具处理后的音频提交至任何平台，用户需自行承担相应责任。

## License

[Apache License 2.0](LICENSE) — Copyright 2024 chowzcgm
