# AudioClean 🎧

一键音频清理工具：**降噪、去背景音、变清晰**，带网页界面和命令行。

## 功能

- 两轮频谱降噪（stationary + non-stationary）
- 低频噪音过滤（70Hz 高通）
- 响度归一化（-19 LUFS，适合语音）
- 统一输出 24kHz 单声道 WAV（适合 TTS 声音克隆训练）
- 网页版：拖拽上传、批量处理、进度显示

## 安装

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## 使用

### 网页界面（推荐）

```bash
python server.py
# 浏览器打开 http://localhost:8891
```

### 命令行

```bash
python clean.py input.mp3
python clean.py input.wav -o output/
```

## 技术栈

noisereduce · librosa · soundfile · pydub · ffmpeg

## 适用场景

- 通话录音 / 视频配音降噪
- TTS 声音克隆训练数据预处理
- 播客、有声书音频提纯
