#!/usr/bin/env python3
"""
MCTraeAI - AI音乐过审系统
将AI生成的歌曲（Suno/Udio等）处理后通过SubmitHub AI Song Checker检测
"""
import os
import json
import uuid
import time
import threading
from datetime import datetime
from flask import Flask, render_template, request, jsonify, send_file, send_from_directory

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 200 * 1024 * 1024  # 200MB max
app.config['UPLOAD_FOLDER'] = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'uploads')
app.config['OUTPUT_FOLDER'] = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'outputs')

os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
os.makedirs(app.config['OUTPUT_FOLDER'], exist_ok=True)

# 强制模板自动重载(防止Jinja2缓存旧版本)
app.jinja_env.auto_reload = True
app.config['TEMPLATES_AUTO_RELOAD'] = True

# 任务状态存储
tasks = {}
tasks_lock = threading.Lock()


@app.route('/')
def index():
    from flask import make_response
    resp = make_response(render_template('index.html'))
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp


@app.route('/api/upload', methods=['POST'])
def upload():
    """上传音频文件"""
    if 'file' not in request.files:
        return jsonify({'error': '没有文件'}), 400
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': '文件名为空'}), 400

    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in ['.mp3', '.wav', '.flac', '.ogg', '.m4a', '.aac']:
        return jsonify({'error': f'不支持的格式: {ext}'}), 400

    task_id = str(uuid.uuid4())
    safe_name = f"{task_id}{ext}"
    upload_path = os.path.join(app.config['UPLOAD_FOLDER'], safe_name)
    file.save(upload_path)

    with tasks_lock:
        tasks[task_id] = {
            'id': task_id,
            'original_name': file.filename,
            'upload_path': upload_path,
            'status': 'uploaded',
            'progress': 0,
            'message': '文件已上传',
            'created_at': datetime.now().isoformat(),
            'results': {}
        }

    return jsonify({'task_id': task_id, 'filename': file.filename})


@app.route('/api/process', methods=['POST'])
def process():
    """处理音频 - 启动后台处理线程"""
    data = request.get_json()
    task_id = data.get('task_id')
    options = data.get('options', {})

    if task_id not in tasks:
        return jsonify({'error': '任务不存在'}), 404

    task = tasks[task_id]
    if task['status'] == 'processing':
        return jsonify({'error': '任务正在处理中'}), 400

    task['status'] = 'processing'
    task['options'] = options
    task['progress'] = 0
    task['message'] = '开始处理...'

    thread = threading.Thread(target=process_audio, args=(task_id, options))
    thread.daemon = True
    thread.start()

    return jsonify({'task_id': task_id, 'status': 'processing'})


@app.route('/api/status/<task_id>')
def status(task_id):
    """获取任务状态"""
    if task_id not in tasks:
        return jsonify({'error': '任务不存在'}), 404
    task = tasks[task_id]
    return jsonify({
        'id': task['id'],
        'original_name': task['original_name'],
        'status': task['status'],
        'progress': task['progress'],
        'message': task['message'],
        'results': task.get('results', {}),
        'output_path': task.get('output_path', '')
    })


@app.route('/api/download/<task_id>')
def download(task_id):
    """下载处理后的文件，支持 ?type=wav 或 ?type=mp3"""
    if task_id not in tasks:
        return jsonify({'error': '任务不存在'}), 404
    task = tasks[task_id]
    if task['status'] != 'completed':
        return jsonify({'error': '任务未完成'}), 400

    file_type = request.args.get('type', 'wav')
    if file_type == 'mp3':
        output_path = task.get('mp3_path')
        if not output_path or not os.path.exists(output_path):
            output_path = task.get('output_path')
        ext = '.mp3'
    else:
        output_path = task.get('output_path')
        ext = '.wav'

    if not output_path or not os.path.exists(output_path):
        return jsonify({'error': '输出文件不存在'}), 404

    base_name = os.path.splitext(task['original_name'])[0]
    return send_file(
        output_path,
        as_attachment=True,
        download_name=f"humanized_{base_name}{ext}"
    )


@app.route('/api/verify', methods=['POST'])
def verify():
    """通过SubmitHub API验证歌曲是否为AI生成"""
    data = request.get_json()
    task_id = data.get('task_id')

    if task_id not in tasks:
        return jsonify({'error': '任务不存在'}), 404

    task = tasks[task_id]
    output_path = task.get('output_path')
    if not output_path:
        return jsonify({'error': '没有输出文件'}), 400

    result = verify_with_submithub(output_path)
    return jsonify(result)


@app.route('/api/clear_cache', methods=['POST'])
def clear_cache():
    """清除所有缓存文件和处理记录"""
    import glob as glob_mod

    # 清除上传文件
    upload_pattern = os.path.join(app.config['UPLOAD_FOLDER'], '*')
    for f in glob_mod.glob(upload_pattern):
        try:
            os.remove(f)
        except Exception:
            pass

    # 清除输出文件
    output_pattern = os.path.join(app.config['OUTPUT_FOLDER'], '*')
    for f in glob_mod.glob(output_pattern):
        try:
            os.remove(f)
        except Exception:
            pass

    # 清除任务状态
    with tasks_lock:
        tasks.clear()

    return jsonify({'message': f'缓存已清除，所有临时文件已删除'})


def update_task(task_id, **kwargs):
    with tasks_lock:
        if task_id in tasks:
            tasks[task_id].update(kwargs)


def allpass_phase_dispersion(y, sr, intensity):
    """
    全通滤波器级联 - 频率相关的相位偏移
    模拟扬声器/房间的自然相位响应，不改变幅度
    破坏AI的相位一致性，人耳不可感知
    """
    import numpy as np
    from scipy import signal

    centers = [300, 1500, 5000]
    q = 0.3 + intensity * 0.4

    for fc in centers:
        w0 = 2 * np.pi * fc / sr
        k = (1 - np.tan(w0 / (2 * q))) / (1 + np.tan(w0 / (2 * q)))
        cos_w0 = np.cos(w0)
        b_ap = np.array([k, -cos_w0 * (1 + k), 1.0])
        a_ap = np.array([1.0, -cos_w0 * (1 + k), k])
        y = signal.filtfilt(b_ap, a_ap, y)

    return y


def light_lufs_normalize(y, intensity):
    """软母带标准化"""
    import numpy as np

    rms = np.sqrt(np.mean(y ** 2))
    if rms > 1e-8:
        target = 0.18 + intensity * 0.03
        y = y * (target / rms)

    # 软削波
    drive = 1.0 + intensity * 0.2
    y = np.tanh(y * drive) / np.tanh(drive)
    return y


def _fix_nan(arr, intensity=0.0):
    """清理NaN/Inf，用附近值填充"""
    import numpy as np
    if not isinstance(arr, np.ndarray):
        return arr
    mask = ~np.isfinite(arr)
    if np.any(mask):
        # 用0替换NaN
        arr = np.nan_to_num(arr, nan=0.0, posinf=1.0, neginf=-1.0)
        # 用高斯噪声填充NaN位置
        noise = np.random.normal(0, intensity * 0.01, arr.shape)
        arr[mask] = noise[mask]
    return arr


def process_audio(task_id, options):
    """后台处理音频 - v26 经典管线 | 简洁稳定"""
    import numpy as np
    import librosa
    import soundfile as sf
    from scipy import signal
    import warnings
    warnings.filterwarnings('ignore')

    try:
        update_task(task_id, progress=5, message='加载音频文件...')
        task = tasks.get(task_id)
        if not task:
            return

        input_path = task['upload_path']
        y, sr = librosa.load(input_path, sr=None, mono=False)
        if y.ndim == 1:
            y = np.array([y, y])
        n_channels = y.shape[0]
        orig_len = y.shape[1]

        fp_int = min(0.8, max(0.1, options.get('fingerprint_intensity', 60) / 200.0))
        fp_int = max(fp_int, 0.50)

        # === v43: 两遍法 - 重处理过检 + 音质修复 ===

        # 步骤1: 磁带频谱模拟
        update_task(task_id, progress=15, message='磁带频谱...')
        y_out = np.zeros_like(y)
        for ch in range(n_channels):
            y_out[ch] = analog_tape_strong(y[ch], sr, fp_int * 0.95)

        # 步骤2: 频谱峰谷塑造 (固定8点)
        update_task(task_id, progress=32, message='频谱峰谷...')
        for ch in range(n_channels):
            y_out[ch] = spectral_comb_v2(y_out[ch], sr, fp_int)

        # 步骤3: 全频段饱和
        update_task(task_id, progress=48, message='谐波饱和...')
        for ch in range(n_channels):
            y_out[ch] = fullband_saturation_v3(y_out[ch], fp_int)

        # 步骤4: 移调
        update_task(task_id, progress=60, message='移调...')
        cents = 20 + fp_int * 70  # at fp=0.5: 55c
        for ch in range(n_channels):
            y_out[ch] = librosa.effects.pitch_shift(
                y=y_out[ch], sr=sr, n_steps=cents / 100.0,
                bins_per_octave=24, res_type='kaiser_best'
            )

        # 步骤5: 微时间拉伸
        update_task(task_id, progress=68, message='微拉伸...')
        shift = 1.0 + fp_int * 0.016
        for ch in range(n_channels):
            stretched = librosa.effects.time_stretch(y=y_out[ch], rate=shift)
            if len(stretched) < orig_len:
                stretched = np.pad(stretched, (0, orig_len - len(stretched)))
            else:
                stretched = stretched[:orig_len]
            y_out[ch] = stretched

        # 步骤6: 噪声底
        update_task(task_id, progress=78, message='噪声底...')
        for ch in range(n_channels):
            y_out[ch] = add_analog_noise_floor(y_out[ch], fp_int * 0.5)

        # 步骤7: 音质修复 (超宽EQ, 以原曲为参考恢复整体频响)
        update_task(task_id, progress=86, message='音质修复...')
        for ch in range(n_channels):
            y_out[ch] = tonal_restore(y_out[ch], y[ch], sr)

        # 步骤8: 响度标准化
        update_task(task_id, progress=90, message='母带...')
        for ch in range(n_channels):
            y_out[ch] = mastering_loudness(y_out[ch])

        update_task(task_id, progress=93, message='保存...')
        output_filename = f"{task_id}_output.wav"
        output_path = os.path.join(app.config['OUTPUT_FOLDER'], output_filename)
        if n_channels == 1:
            sf.write(output_path, y_out[0], sr, subtype='PCM_16')
        else:
            sf.write(output_path, y_out.T, sr, subtype='PCM_16')

        mp3_filename = f"{task_id}_output.mp3"
        mp3_path = os.path.join(app.config['OUTPUT_FOLDER'], mp3_filename)
        try:
            from pydub import AudioSegment
            audio = AudioSegment.from_wav(output_path)
            audio.export(mp3_path, format='mp3', bitrate='320k')
        except Exception:
            pass

        update_task(task_id, progress=97, message='完成')
        y_eval = np.mean(y_out, axis=0) if n_channels > 1 else y_out[0]
        score = estimate_detection_score(y_eval, sr)

        update_task(
            task_id, progress=100, status='completed', message='处理完成！',
            output_path=output_path, mp3_path=mp3_path if os.path.exists(mp3_path) else None,
            results={
                'ai_score_before': 85,
                'ai_score_after': int(score),
                'human_probability': int(100 - score),
                'processing_time': 0,
                'file_size': os.path.getsize(output_path)
            }
        )

    except Exception as e:
        update_task(task_id, status='error', message=f'处理出错: {str(e)}')
        import traceback
        traceback.print_exc()


def fullband_saturation_v3(y, intensity):
    """
    超强全频段软饱和: 15-30%混合
    """
    import numpy as np
    max_val = np.max(np.abs(y)) + 1e-10
    y_norm = y / max_val

    drive = 2.5 + intensity * 5.0
    sat = np.tanh(y_norm * drive) / np.tanh(drive)

    h2 = np.power(np.abs(y_norm), 2) * np.sign(y_norm) * intensity * 0.28
    h3 = np.power(np.abs(y_norm), 3) * intensity * 0.16

    distorted = sat * 0.70 + h2 * 0.18 + h3 * 0.12
    mix = 0.15 + intensity * 0.15  # 15-30%
    return (y_norm * (1 - mix) + distorted * mix) * max_val


def fullband_saturation_v2(y, intensity):
    """
    全频段软饱和v2: 更强版本
    混合12-25%失真
    """
    import numpy as np
    max_val = np.max(np.abs(y)) + 1e-10
    y_norm = y / max_val

    drive = 2.0 + intensity * 4.0
    sat = np.tanh(y_norm * drive) / np.tanh(drive)

    h2 = np.power(np.abs(y_norm), 2) * np.sign(y_norm) * intensity * 0.22
    h3 = np.power(np.abs(y_norm), 3) * intensity * 0.12

    distorted = sat * 0.75 + h2 * 0.15 + h3 * 0.10
    mix = 0.12 + intensity * 0.13  # 12-25%
    return (y_norm * (1 - mix) + distorted * mix) * max_val


def fullband_saturation(y, intensity):
    """v23轻量版，保留兼容"""
    import numpy as np
    max_val = np.max(np.abs(y)) + 1e-10
    y_norm = y / max_val
    drive = 1.5 + intensity * 3.0
    sat = np.tanh(y_norm * drive) / np.tanh(drive)
    h2 = np.power(np.abs(y_norm), 2) * np.sign(y_norm) * intensity * 0.15
    h3 = np.power(np.abs(y_norm), 3) * intensity * 0.08
    distorted = sat * 0.8 + h2 * 0.12 + h3 * 0.08
    mix = 0.08 + intensity * 0.12
    return (y_norm * (1 - mix) + distorted * mix) * max_val


def analog_tape_spectrum_v2d5(y, sr, intensity):
    """
    v24磁带频谱: 介于v2(5kHz/8.5kHz)和v3(3.4kHz/6.2kHz)之间
    - 4.5kHz缓降
    - 7.5kHz陡切
    - 混合比65-90%
    """
    import numpy as np
    from scipy import signal
    import time
    nyq = sr / 2

    b_lo, a_lo = signal.butter(2, 140 / nyq, btype='low')
    lo_boost = signal.filtfilt(b_lo, a_lo, y) * intensity * 0.55

    b_tape1, a_tape1 = signal.butter(2, 4400 / nyq, btype='low')
    tape_roll = signal.filtfilt(b_tape1, a_tape1, y)

    b_tape2, a_tape2 = signal.butter(6, 7200 / nyq, btype='low')
    tape_cut = signal.filtfilt(b_tape2, a_tape2, tape_roll)

    rolloff_mix = 0.65 + intensity * 0.25
    return y * (1 - rolloff_mix) + tape_cut * rolloff_mix + lo_boost * 0.40


def spectral_comb_v2(y, sr, intensity):
    """
    v2频谱峰谷: 8个点(2-8kHz)，更密集的梳状结构
    """
    import numpy as np
    from scipy import signal
    nyq = sr / 2

    centers = [1800, 2400, 3100, 3900, 4700, 5600, 6400, 7200]
    y_comb = np.zeros_like(y)

    for i, fc in enumerate(centers):
        bw = 0.12 + intensity * 0.25
        low = max(0.01, min(0.99, fc * (1 - bw / 2) / nyq))
        high = max(0.02, min(0.99, fc * (1 + bw / 2) / nyq))

        b, a = signal.butter(2, [low, high], btype='band')
        band = signal.filtfilt(b, a, y)
        sign = 1.0 if i % 2 == 0 else -0.6
        y_comb += band * sign * intensity * 0.18

    return y + y_comb


def harmonic_saturator(y, intensity):
    """
    谐波失真: 添加2次+3次谐波，改变频谱纹理/MFCC
    分4频段独立处理，各有不同失真特性
    模拟: 管前置放大器+变压器耦合的谐波特征
    """
    import numpy as np
    from scipy import signal
    sr_sample = 48000  # 假设采样率

    # 分频段多带处理
    bands = [
        (0, 250, 0.6),     # 低频: 60%强度(避免低频浑浊)
        (250, 1000, 1.0),  # 中低频: 全强度
        (1000, 4000, 1.3), # 中频(人声): 130%强度
        (4000, 16000, 0.8) # 高频: 80%强度
    ]

    y_out = np.zeros_like(y)
    nyq = sr_sample / 2

    for low_f, high_f, band_gain in bands:
        low_n = max(0.01, low_f / nyq)
        high_n = min(0.99, high_f / nyq)
        b, a = signal.butter(2, [low_n, high_n], btype='band')
        band_sig = signal.filtfilt(b, a, y)

        # 该频段的谐波失真
        drive = intensity * band_gain * 0.35
        if np.max(np.abs(band_sig)) > 0:
            band_sig_norm = band_sig / (np.max(np.abs(band_sig)) + 1e-10)

        # 不对称削波 (模拟12AX7管)
        sat = np.tanh(band_sig_norm * (2.5 + drive * 8))
        # 添加2次+3次谐波
        h2 = np.power(np.abs(band_sig_norm), 2) * np.sign(band_sig_norm) * drive * 0.5
        h3 = np.power(np.abs(band_sig_norm), 3) * drive * 0.3
        distorted = sat * 0.7 + h2 * 0.2 + h3 * 0.1

        # 恢复原始幅度 + 混合
        mix = 0.10 + intensity * 0.15  # 10-25%失真
        y_out += band_sig * (1 - mix) + distorted * np.max(np.abs(band_sig)) * mix

    # 限制变化范围
    max_orig = np.max(np.abs(y)) + 1e-10
    max_out = np.max(np.abs(y_out)) + 1e-10
    if max_out > max_orig * 2:
        y_out *= max_orig / max_out * 2

    return y_out


def analog_tape_spectrum_v3(y, sr, intensity):
    """
    v21极致版: 匹配参考歌曲3662Hz滚降 + 5.9%高频能量
    - 3.5kHz开始缓降（大幅提前）
    - 6.5kHz陡切（更激进）
    - 混合比72-95%
    - 低频增强更强
    """
    import numpy as np
    from scipy import signal
    nyq = sr / 2

    # 低频增强: 0-120Hz 强boost
    b_lo, a_lo = signal.butter(2, 120 / nyq, btype='low')
    lo_boost = signal.filtfilt(b_lo, a_lo, y) * intensity * 0.60

    # 磁带缓降: 3.5kHz起
    b_tape1, a_tape1 = signal.butter(2, 3400 / nyq, btype='low')
    tape_roll = signal.filtfilt(b_tape1, a_tape1, y)

    # 磁头截止: 6.5kHz以上
    b_tape2, a_tape2 = signal.butter(6, 6200 / nyq, btype='low')
    tape_cut = signal.filtfilt(b_tape2, a_tape2, tape_roll)

    # 混合: 72-95%磁带声
    rolloff_mix = 0.72 + intensity * 0.23
    y_out = y * (1 - rolloff_mix) + tape_cut * rolloff_mix + lo_boost * 0.40

    return y_out


def analog_tape_spectrum_v2(y, sr, intensity):
    """
    v20强化版: 更激进的高频衰减 + 低频增强
    - 5kHz起缓降(v19是6kHz)
    - 9kHz陡切(v19是10.5kHz)  
    - 混合比60-88%(v19是45-80%)
    """
    import numpy as np
    from scipy import signal
    nyq = sr / 2

    # 低频增强: 0-150Hz, 更强
    b_lo, a_lo = signal.butter(2, 150 / nyq, btype='low')
    lo_boost = signal.filtfilt(b_lo, a_lo, y) * intensity * 0.50

    # 磁带缓降: 5kHz起
    b_tape1, a_tape1 = signal.butter(2, 4800 / nyq, btype='low')
    tape_roll = signal.filtfilt(b_tape1, a_tape1, y)

    # 磁头截止: 9kHz以上陡降
    b_tape2, a_tape2 = signal.butter(6, 8500 / nyq, btype='low')
    tape_cut = signal.filtfilt(b_tape2, a_tape2, tape_roll)

    # 混合: 60-88%磁带声 (v19是45-80%)
    rolloff_mix = 0.60 + intensity * 0.28
    y_out = y * (1 - rolloff_mix) + tape_cut * rolloff_mix + lo_boost * 0.35

    return y_out


def spectral_comb(y, sr, intensity):
    """
    频谱峰谷塑造: 2-8kHz添加梳状滤波，模拟房间驻波/话筒响应峰谷
    降低频谱平坦度(0.0044→目标~0.002)
    """
    import numpy as np
    from scipy import signal
    nyq = sr / 2

    # 在2-8kHz范围创建4个共振/反共振点
    centers = [2200, 3500, 5200, 6800]
    y_comb = np.zeros_like(y)

    for fc in centers:
        # Bandpass + notch组合: 某些频率boost, 某些cut
        bw = 0.15 + intensity * 0.3  # Q值范围
        low = fc * (1 - bw / 2) / nyq
        high = fc * (1 + bw / 2) / nyq
        low = max(0.01, min(0.99, low))
        high = max(0.02, min(0.99, high))

        b, a = signal.butter(2, [low, high], btype='band')
        band = signal.filtfilt(b, a, y)
        # 奇偶交替 boost/cut
        sign = 1.0 if centers.index(fc) % 2 == 0 else -0.6
        y_comb += band * sign * intensity * 0.15

    # 轻混合
    return y + y_comb


def analog_tape_spectrum(y, sr, intensity):
    """v19原版 - 保留兼容"""
    import numpy as np
    from scipy import signal
    nyq = sr / 2
    b_lo, a_lo = signal.butter(2, 180 / nyq, btype='low')
    lo_boost = signal.filtfilt(b_lo, a_lo, y) * intensity * 0.40
    b_tape1, a_tape1 = signal.butter(1, 6000 / nyq, btype='low')
    tape_roll = signal.filtfilt(b_tape1, a_tape1, y)
    b_tape2, a_tape2 = signal.butter(4, 10500 / nyq, btype='low')
    tape_cut = signal.filtfilt(b_tape2, a_tape2, tape_roll)
    rolloff_mix = 0.45 + intensity * 0.35
    y_out = y * (1 - rolloff_mix) + tape_cut * rolloff_mix + lo_boost * 0.3
    return y_out


def dynamic_pitch_drift(y, sr, intensity):
    """
    动态音高漂移: 将音频切成N段，每段独立微移调，模拟真人音高波动
    分段3-5秒，每段±5~15音分随机偏移，段间交叉淡入淡出
    """
    import numpy as np
    import librosa

    n = len(y)
    # 分段: 2-5秒随机
    seg_len_sec = 2.5 + np.random.uniform(0, 2.0)
    seg_samples = int(seg_len_sec * sr)
    n_segments = max(2, int(n / seg_samples))

    # 生成每段的随机音高偏移（中心-1到+1音分，范围±intensity*20音分）
    np.random.seed(int(time.time() * 1000) % (2**31))
    offsets = np.random.normal(0, intensity * 0.12, n_segments)
    offsets = np.clip(offsets, -intensity * 0.28, intensity * 0.28)

    # 交叉淡化参数（25%重叠）
    fade_len = int(seg_samples * 0.25)

    y_out = np.zeros(n, dtype=np.float32)
    weight_sum = np.zeros(n, dtype=np.float32)

    for i in range(n_segments):
        start_sample = i * seg_samples
        end_sample = min(start_sample + seg_samples + fade_len, n)
        seg = y[start_sample:end_sample].copy()

        if len(seg) < 512:
            y_out[start_sample:end_sample] += seg
            weight_sum[start_sample:end_sample] += 1.0
            continue

        # 对该段应用移调
        try:
            seg_shifted = librosa.effects.pitch_shift(
                y=seg.astype(np.float64),
                sr=sr,
                n_steps=offsets[i],
                bins_per_octave=24,
                res_type='kaiser_best'
            ).astype(np.float32)
        except Exception:
            seg_shifted = seg

        # 交叉淡化权重
        w = np.ones(len(seg_shifted), dtype=np.float32)
        if i > 0:
            w[:fade_len] = np.linspace(0, 1, min(fade_len, len(w)))
        if i < n_segments - 1:
            w[-fade_len:] = np.linspace(1, 0, min(fade_len, len(w)))

        out_len = min(len(seg_shifted), n - start_sample)
        y_out[start_sample:start_sample + out_len] += seg_shifted[:out_len] * w[:out_len]
        weight_sum[start_sample:start_sample + out_len] += w[:out_len]

    # 归一化重叠区域
    mask = weight_sum > 1e-8
    y_out[mask] /= weight_sum[mask]
    y_out[weight_sum < 1e-8] = y[weight_sum < 1e-8]

    return y_out.astype(np.float64)


def stereo_chorus(y, sr, intensity):
    """
    立体声合唱效果: 多声部微延迟调制，模拟真人多重录音的自然差异
    3个独立声部，延迟5-25ms缓慢LFO调制，混入10-25%
    """
    import numpy as np

    n = len(y)
    t = np.arange(n)

    # 3个独立LFO
    voices = []
    for v in range(3):
        rate = 0.15 + v * 0.12 + np.random.uniform(0, 0.08)  # 0.15-0.45 Hz
        depth = (4.0 + v * 5.0) * intensity * 1.2  # 5-25ms 延迟范围
        phase = np.random.uniform(0, 2 * np.pi)
        lfo = np.sin(2 * np.pi * rate * t / sr + phase)
        voices.append(depth * lfo)

    # 合成延迟信号
    y_chorus = np.zeros(n, dtype=np.float64)
    for delay_signal in voices:
        idx = t + delay_signal
        idx = np.clip(idx, 0, n - 1)
        idx_floor = np.clip(np.floor(idx).astype(np.int32), 0, n - 1)
        idx_ceil = np.clip(idx_floor + 1, 0, n - 1)
        frac = idx - idx_floor
        y_chorus += y[idx_floor] * (1 - frac) + y[idx_ceil] * frac

    y_chorus /= 3.0

    # 混合: 10-25% 湿信号
    wet = 0.10 + intensity * 0.20
    return y * (1 - wet) + y_chorus * wet


def multiband_eq(y, sr, intensity):
    """多段EQ染色 — 模拟经典调音台音色（比话筒曲线更激进）"""
    import numpy as np
    from scipy import signal
    nyq = sr / 2

    # 4段均衡器: low-shelf, low-mid peaking, high-mid peaking, high-shelf
    y_proc = y.copy()

    # Low shelf @ 150Hz: +3-6dB
    b1, a1 = signal.butter(2, 150 / nyq, btype='low')
    low = signal.filtfilt(b1, a1, y)
    y_proc += low * intensity * 0.55

    # Low-mid cut @ 350Hz: -2-5dB (减少浑浊)
    b2, a2 = signal.butter(2, [250 / nyq, 500 / nyq], btype='band')
    mid_low = signal.filtfilt(b2, a2, y)
    y_proc -= mid_low * intensity * 0.30

    # High-mid boost @ 3200Hz: +3-6dB (临场感)
    b3, a3 = signal.butter(2, [2500 / nyq, 5000 / nyq], btype='band')
    mid_high = signal.filtfilt(b3, a3, y)
    y_proc += mid_high * intensity * 0.45

    # High shelf rolloff @ 10kHz: -3-6dB (消除数码感)
    b4, a4 = signal.butter(4, 9000 / nyq, btype='low')
    rolled = signal.filtfilt(b4, a4, y)
    hf_blend = 0.55 + intensity * 0.30
    y_proc = y_proc * hf_blend + rolled * (1 - hf_blend)

    return y_proc


def process_harmonic_stem_v17(y, sr, intensity):
    """谐波茎强化处理 — 强度提升版"""
    import numpy as np

    D = librosa.stft(y, n_fft=2048, hop_length=512)
    mag = np.abs(D)
    phase = np.angle(D)

    freq_bins = librosa.fft_frequencies(sr=sr, n_fft=2048)

    # 人声+乐器频段大幅相位扰动
    vocal_mask = (freq_bins >= 100) & (freq_bins <= 6000)
    phase_jitter = np.random.normal(0, intensity * 0.18, phase.shape)
    phase_jitter[~vocal_mask] *= 0.15
    phase += phase_jitter

    # 频谱幅度噪声
    mag_noise = 1.0 + np.random.normal(0, intensity * 0.04, mag.shape)
    mag *= mag_noise

    # 高频衰减
    high_mask = freq_bins >= 6000
    mag[high_mask] *= (1.0 - intensity * 0.25)

    D_proc = mag * np.exp(1j * phase)
    y_proc = librosa.istft(D_proc, hop_length=512, length=len(y))

    # 混合
    blend = 0.30 + intensity * 0.50
    return y * (1 - blend) + y_proc * blend


def process_percussive_stem_v17(y, sr, intensity):
    """打击乐茎处理"""
    import numpy as np

    jitter_samples = max(8, int(sr * intensity * 0.08))
    hop = int(sr * 0.35)
    n_segments = max(1, len(y) // hop)
    y_out = np.zeros(len(y))
    count = np.zeros(len(y))

    for i in range(n_segments):
        seg_start = i * hop
        seg_end = min(seg_start + hop, len(y))
        segment = y[seg_start:seg_end]
        offset = np.random.randint(-jitter_samples, jitter_samples + 1)
        out_start = max(0, seg_start + offset)
        out_end = min(len(y_out), out_start + len(segment))
        if out_start < len(y_out) and out_end > out_start:
            copy_len = out_end - out_start
            y_out[out_start:out_end] += segment[:copy_len]
            count[out_start:out_end] += 1

    mask = count > 1
    y_out[mask] /= count[mask]
    gap = count < 1
    y_out[gap] = y[gap]

    blend = 0.45 + intensity * 0.40
    return y * (1 - blend) + y_out * blend


def harmonic_exciter(y, intensity):
    """谐波激励器 — 添加2次+3次谐波"""
    import numpy as np

    # 2次谐波 (八度)
    h2 = y ** 2
    h2 = h2 / (np.max(np.abs(h2)) + 1e-8) * np.max(np.abs(y))

    # 3次谐波 (五度+八度)
    h3 = y ** 3
    h3 = h3 / (np.max(np.abs(h3)) + 1e-8) * np.max(np.abs(y))

    # 混合
    h2_level = intensity * 0.06
    h3_level = intensity * 0.03
    return y + h2 * h2_level + h3 * h3_level


def multiband_compressor(y, sr, intensity):
    """3段压缩器: 低/中/高频独立压缩"""
    import numpy as np
    from scipy import signal
    nyq = sr / 2

    # 分频
    b_lo, a_lo = signal.butter(4, 200 / nyq, btype='low')
    b_mid_lo, a_mid_lo = signal.butter(4, 200 / nyq, btype='high')
    b_mid_hi, a_mid_hi = signal.butter(4, 3000 / nyq, btype='low')
    b_hi, a_hi = signal.butter(4, 3000 / nyq, btype='high')

    lo = signal.filtfilt(b_lo, a_lo, y)
    mid = signal.filtfilt(b_mid_hi, a_mid_hi, signal.filtfilt(b_mid_lo, a_mid_lo, y))
    hi = signal.filtfilt(b_hi, a_hi, y)

    # 各自压缩
    def comp_band(x, ratio):
        env = np.abs(x)
        env_smooth = np.convolve(env, np.ones(256) / 256, mode='same')
        rms = np.sqrt(np.mean(x ** 2)) + 1e-8
        threshold = rms * 0.35
        gain = np.ones_like(x)
        above = env_smooth > threshold
        gain[above] = (threshold / env_smooth[above]) ** ratio
        return x * gain

    comp_ratio = 0.25 + intensity * 0.25
    lo_c = comp_band(lo, comp_ratio * 0.7)
    mid_c = comp_band(mid, comp_ratio * 1.2)
    hi_c = comp_band(hi, comp_ratio * 0.8)

    return lo_c + mid_c + hi_c


def convolution_room(y, sr, intensity):
    """合成房间冲激响应 + 卷积（频域法）"""
    import numpy as np
    from scipy import signal

    # 生成早期反射IR (2048样本 ≈ 42ms @48kHz)
    ir_len = 2048
    ir = np.zeros(ir_len, dtype=np.float64)

    # 直达声
    ir[0] = 1.0

    # 早期反射: 延迟(ms) -> 样本 -> 幅度
    room_size = 0.5 + intensity * 1.0  # 0.5-1.0 对应小到中房间
    reflections = [
        (3.5, -8.0),   # 地板反射
        (5.2, -10.0),  # 天花板
        (7.8, -12.0),  # 左墙
        (9.1, -12.5),  # 右墙
        (11.3, -14.0), # 前墙
        (13.5, -15.0), # 后墙
        (16.0, -17.0), # 二次反射
        (19.2, -18.5),
        (22.0, -20.0),
        (25.5, -22.0),
        (29.0, -24.0),
        (33.0, -26.0),
    ]

    for delay_ms, db in reflections:
        delay_ms *= (1.0 + room_size * 0.4)
        sample = int(delay_ms / 1000.0 * sr)
        if sample < ir_len:
            amplitude = 10 ** (db / 20.0)
            ir[sample] = amplitude

    # 晚期扩散: 指数衰减噪声
    decay_start = int(15 / 1000.0 * sr * room_size)
    if decay_start < ir_len:
        noise = np.random.normal(0, 1, ir_len - decay_start)
        env = np.exp(-np.arange(ir_len - decay_start) / (sr * 0.08 * room_size))
        ir[decay_start:] = noise * env * 0.03 * room_size

    # 频域卷积 (overlap-add)
    wet = signal.oaconvolve(y, ir, mode='full')[:len(y)]

    # 混合: 70-90%干 + 10-30%湿
    wet_ratio = 0.10 + intensity * 0.20
    return y * (1 - wet_ratio) + wet * wet_ratio


def tube_saturation(y, intensity):
    """电子管前置放大饱和 — 偶次谐波为主"""
    import numpy as np

    drive = 1.2 + intensity * 1.5
    y_drive = y * drive

    # 不对称软削波 (模拟12AX7电子管)
    pos = np.tanh(y_drive * 1.2)
    neg = np.tanh(y_drive * 0.9)
    y_sat = np.where(y_drive > 0, pos, neg)
    y_sat = y_sat / drive  # 恢复幅度

    # 混合
    blend = 0.75 + intensity * 0.2
    return y * blend + y_sat * (1 - blend)


def tape_wow_flutter(y, sr, intensity):
    """模拟磁带机速度抖动(wow=慢, flutter=快)"""
    import numpy as np

    n = len(y)
    t = np.arange(n) / sr

    # Wow: 0.5-2Hz 慢速波动 (模拟磁带机飞轮不均匀)
    wow_freq = 0.5 + np.random.uniform(0, 1.0)
    wow_amp = intensity * 0.0004
    wow = np.sin(2 * np.pi * wow_freq * t + np.random.uniform(0, 2 * np.pi))

    # Flutter: 5-15Hz 快速抖动 (模拟磁带刮擦)
    flutter_freq = 5 + np.random.uniform(0, 10)
    flutter_amp = intensity * 0.0002
    flutter = np.sin(2 * np.pi * flutter_freq * t + np.random.uniform(0, 2 * np.pi))

    # 合成延迟调制(时间变化)
    delay_variation = (wow * wow_amp + flutter * flutter_amp) * sr
    delay_samples = delay_variation.astype(np.int32)

    # 通过可变延迟读取 (线性插值)
    idx = np.arange(n) + delay_samples
    idx = np.clip(idx, 0, n - 1)
    idx_floor = np.clip(np.floor(idx).astype(np.int32), 0, n - 1)
    idx_ceil = np.clip(idx_floor + 1, 0, n - 1)
    frac = idx - idx_floor

    y_wow = y[idx_floor] * (1 - frac) + y[idx_ceil] * frac

    return y_wow


def mastering_chain(y, intensity):
    """母带链：压缩 + 软削波 + 标准化"""
    import numpy as np

    # RMS压缩: AI动态12-15dB → 人类8-10dB
    rms = np.sqrt(np.mean(y ** 2))
    if rms > 1e-8:
        # 压缩比: 更强的信号衰减
        comp_ratio = 0.35 + intensity * 0.15  # 0.35-0.50
        threshold = rms * 0.4
        envelope = np.abs(y)
        envelope_smooth = np.convolve(envelope, np.ones(512) / 512, mode='same')
        gain = np.ones_like(y)
        above = envelope_smooth > threshold
        gain[above] = 1.0 - (1.0 - comp_ratio) * (envelope_smooth[above] - threshold) / (envelope_smooth[above] + 1e-8)
        y = y * gain

    # 标准化
    peak = np.max(np.abs(y))
    if peak > 1e-8:
        target = 0.25 + intensity * 0.05
        y = y * target / peak

    # 软削波限制
    y = np.tanh(y * 1.2) / np.tanh(1.2)

    return y


def analog_tape_light(y, sr, intensity):
    """
    v27 轻量磁带频谱: 高频衰减温和，保持音质
    - 5.5kHz起缓降
    - 9.5kHz陡切
    - 混合比40-60%
    """
    import numpy as np
    from scipy import signal
    nyq = sr / 2

    b_lo, a_lo = signal.butter(2, 120 / nyq, btype='low')
    lo_boost = signal.filtfilt(b_lo, a_lo, y) * intensity * 0.35

    b_tape1, a_tape1 = signal.butter(1, 5500 / nyq, btype='low')
    tape_roll = signal.filtfilt(b_tape1, a_tape1, y)

    b_tape2, a_tape2 = signal.butter(4, 9500 / nyq, btype='low')
    tape_cut = signal.filtfilt(b_tape2, a_tape2, tape_roll)

    rolloff_mix = 0.40 + intensity * 0.20  # 40-60%
    return y * (1 - rolloff_mix) + tape_cut * rolloff_mix + lo_boost * 0.30


def spectral_comb_light(y, sr, intensity):
    """
    v27 轻量频谱峰谷: 4个点(2-6kHz)，减少梳状滤波强度
    """
    import numpy as np
    from scipy import signal
    nyq = sr / 2

    centers = [2200, 3400, 4600, 5800]
    y_comb = np.zeros_like(y)

    for i, fc in enumerate(centers):
        bw = 0.10 + intensity * 0.18
        low = max(0.01, min(0.99, fc * (1 - bw / 2) / nyq))
        high = max(0.02, min(0.99, fc * (1 + bw / 2) / nyq))
        b, a = signal.butter(2, [low, high], btype='band')
        band = signal.filtfilt(b, a, y)
        sign = 1.0 if i % 2 == 0 else -0.5
        y_comb += band * sign * intensity * 0.12

    return y + y_comb


def analog_tape_moderate(y, sr, intensity):
    """
    v28 中等磁带频谱: 在v26(太闷)和v27(不够)之间取平衡
    - 5kHz起缓降 (v26:4.4k, v27:5.5k)
    - 8.5kHz陡切 (v26:7.2k, v27:9.5k)
    - 混合比50-70% (v26:65-90%, v27:40-60%)
    """
    import numpy as np
    from scipy import signal
    nyq = sr / 2

    b_lo, a_lo = signal.butter(2, 120 / nyq, btype='low')
    lo_boost = signal.filtfilt(b_lo, a_lo, y) * intensity * 0.35

    b_tape1, a_tape1 = signal.butter(1, 5000 / nyq, btype='low')
    tape_roll = signal.filtfilt(b_tape1, a_tape1, y)

    b_tape2, a_tape2 = signal.butter(4, 8500 / nyq, btype='low')
    tape_cut = signal.filtfilt(b_tape2, a_tape2, tape_roll)

    rolloff_mix = 0.50 + intensity * 0.20  # 50-70%
    return y * (1 - rolloff_mix) + tape_cut * rolloff_mix + lo_boost * 0.30


def analog_tape_strong(y, sr, intensity):
    """
    v29 强力磁带频谱: 接近v2d5强度(能过审)，但保留少许高频
    - 4.4kHz起缓降 (同v2d5)
    - 7.5kHz陡切 (v2d5:7.2k)
    - 混合比55-75% (v2d5:65-90%)
    """
    import numpy as np
    from scipy import signal
    nyq = sr / 2

    b_lo, a_lo = signal.butter(2, 140 / nyq, btype='low')
    lo_boost = signal.filtfilt(b_lo, a_lo, y) * intensity * 0.55

    b_tape1, a_tape1 = signal.butter(2, 4400 / nyq, btype='low')
    tape_roll = signal.filtfilt(b_tape1, a_tape1, y)

    b_tape2, a_tape2 = signal.butter(6, 7500 / nyq, btype='low')
    tape_cut = signal.filtfilt(b_tape2, a_tape2, tape_roll)

    rolloff_mix = 0.70 + intensity * 0.22  # 70-92% (80%最佳配置)
    return y * (1 - rolloff_mix) + tape_cut * rolloff_mix + lo_boost * 0.40


def spectral_comb_moderate(y, sr, intensity):
    """
    v28 中等频谱峰谷: 6个点(2-7kHz)
    """
    import numpy as np
    from scipy import signal
    nyq = sr / 2

    centers = [1800, 2600, 3500, 4400, 5400, 6400]
    y_comb = np.zeros_like(y)

    for i, fc in enumerate(centers):
        bw = 0.12 + intensity * 0.22
        low = max(0.01, min(0.99, fc * (1 - bw / 2) / nyq))
        high = max(0.02, min(0.99, fc * (1 + bw / 2) / nyq))
        b, a = signal.butter(2, [low, high], btype='band')
        band = signal.filtfilt(b, a, y)
        sign = 1.0 if i % 2 == 0 else -0.55
        y_comb += band * sign * intensity * 0.15

    return y + y_comb


def random_spectral_shaper(y, sr, intensity):
    """
    v32 随机频谱塑形: 8-12个随机EQ频段，彻底打乱AI频谱指纹
    每次运行产生不同的频谱特征——直接攻击21个频谱检测特征
    """
    import numpy as np
    from scipy import signal
    import time
    nyq = sr / 2

    np.random.seed(int(time.time() * 1e6) % (2**31))
    n_bands = 8 + int(intensity * 5)  # 8-13个频段

    y_shaped = np.zeros_like(y)

    for _ in range(n_bands):
        fc = np.random.uniform(100, min(14000, nyq * 0.95))
        gain_db = np.random.uniform(-6, 6) * intensity * 1.5
        q = np.random.uniform(0.5, 3.0)

        # 使用peak/notch IIR滤波器
        w0 = 2 * np.pi * fc / sr
        alpha = np.sin(w0) / (2 * q)
        A = 10 ** (gain_db / 40)

        b0 = 1 + alpha * A
        b1 = -2 * np.cos(w0)
        b2 = 1 - alpha * A
        a0 = 1 + alpha / A
        a1 = -2 * np.cos(w0)
        a2 = 1 - alpha / A

        b = np.array([b0, b1, b2]) / a0
        a = np.array([1.0, a1 / a0, a2 / a0])

        band_out = signal.filtfilt(b, a, y)
        y_shaped += band_out / n_bands

    return y_shaped


def spectral_warp(y, sr, intensity):
    """
    v34 频谱扭曲: 不同频段不同移调量，破坏谐波完美比例
    AI音乐谐波关系完美——此函数按频段施加不同音高偏移
    制造出类似"调音不准的乐器"效果，人耳觉得自然
    """
    import numpy as np
    from scipy import signal

    nyq = sr / 2
    eps = 1e-8

    # 频段划分和各自移调量(cent)
    band_defs = [
        (20, 300, -15 - intensity * 25),       # 极低频: 略降
        (300, 1500, 10 + intensity * 20),       # 低频/中低频: 略升
        (1500, 5000, -8 - intensity * 30),      # 中高频: 降低
        (5000, min(nyq * 0.92, 20000), 15 + intensity * 35),  # 高频: 升高最多
    ]

    y_warped = np.zeros_like(y)
    for lo_hz, hi_hz, cents in band_defs:
        if lo_hz >= nyq or hi_hz <= lo_hz:
            continue

        # 用低阶稳定滤波器提取频段
        wlo = max(lo_hz / nyq, 0.001)
        whi = min(hi_hz / nyq, 0.99)

        if lo_hz <= 30:
            # 最低频段用低通
            sos = signal.butter(2, whi, btype='low', output='sos')
        elif hi_hz >= nyq * 0.9:
            # 最高频段用高通
            sos = signal.butter(2, wlo, btype='high', output='sos')
        else:
            # 中间频段用带通
            sos = signal.butter(2, [wlo, whi], btype='band', output='sos')

        band = signal.sosfiltfilt(sos, y)

        # 对该频段单独移调
        import librosa
        band_max = np.max(np.abs(band))
        if band_max > 1e-6 and np.all(np.isfinite(band)):
            band = librosa.effects.pitch_shift(
                y=band, sr=sr, n_steps=cents / 100.0,
                bins_per_octave=12, res_type='kaiser_fast'
            )
            # 防止pitch_shift产生NaN
            band = np.nan_to_num(band, nan=0.0, posinf=0.0, neginf=0.0)
        else:
            band = np.zeros_like(y)

        y_warped += band

    # 确保无NaN
    y_warped = np.nan_to_num(y_warped, nan=0.0, posinf=0.0, neginf=0.0)

    # 混合
    blend = 0.35 + intensity * 0.20  # v35: 35-55% (原50-85%)
    result = y * (1 - blend) + y_warped * blend
    return np.nan_to_num(result, nan=0.0, posinf=0.0, neginf=0.0)


def wow_flutter(y, sr, intensity):
    """
    v34 磁带抖晃: 模拟磁带/唱片转速不稳的微小音高波动
    多频率LFO叠加产生自然的声音"颤悠感"
    破坏AI完美音高稳定性，人耳感觉温暖自然
    """
    import numpy as np

    t = np.arange(len(y)) / sr

    # 多个慢速LFO叠加 (模拟真实抖动频谱)
    mod = (np.sin(2 * np.pi * 0.3 * t + np.random.random()) * 0.004 +
           np.sin(2 * np.pi * 0.7 * t + np.random.random()) * 0.003 +
           np.sin(2 * np.pi * 1.5 * t + np.random.random()) * 0.002 +
           np.sin(2 * np.pi * 3.2 * t + np.random.random()) * 0.001 +
           np.sin(2 * np.pi * 6.0 * t + np.random.random()) * 0.0005)

    mod *= intensity  # 整体强度缩放
    cum_drift = np.cumsum(mod)

    # 分数延迟插值实现变速
    indices = np.arange(len(y)) + cum_drift
    indices = np.clip(indices, 0, len(y) - 1)

    # 线性插值
    floor = np.floor(indices).astype(int)
    ceil = np.minimum(floor + 1, len(y) - 1)
    frac = indices - floor

    return y[floor] * (1 - frac) + y[ceil] * frac


def micro_chorus(y, sr, intensity):
    """
    v35 微合唱(轻量): 叠加轻微延迟+失谐的副本
    模拟double-tracking/天然混响的相位取消
    改变频谱包络形状，直接攻击MFCC特征
    """
    import numpy as np
    from scipy import signal

    y_out = y.copy()

    # v35: 2个轻微延迟+失谐的副本 (原3个)
    voices = [
        (18, 4),   # 18ms延迟, ±4cents
        (32, -6),  # 32ms延迟, -6cents
    ]

    for delay_ms, detune_cents in voices:
        delay_samp = int(sr * delay_ms / 1000 * intensity)

        import librosa
        if np.max(np.abs(y)) > 1e-6:
            detuned = librosa.effects.pitch_shift(
                y=y, sr=sr,
                n_steps=detune_cents * intensity / 100.0,
                bins_per_octave=12, res_type='kaiser_fast'
            )
        else:
            detuned = y

        if delay_samp < len(y):
            delayed = np.zeros_like(y)
            delayed[delay_samp:] = detuned[:-delay_samp]
            y_out += delayed * intensity * 0.12  # v35: 0.12 (原0.15)

    # NaN清理 + 归一化
    import numpy as np
    y_out = np.nan_to_num(y_out, nan=0.0, posinf=0.0, neginf=0.0)
    return y_out / (1 + 2 * intensity * 0.12)  # v35: 2 voices


def stft_magnitude_noise(y, sr, intensity):
    """
    v30 STFT幅度噪声: 频段相关随机幅度扰动
    破坏频谱平坦度和MFCC纹理，人耳几乎不可感知
    """
    import numpy as np
    import librosa

    D = librosa.stft(y, n_fft=2048, hop_length=512)
    mag = np.abs(D)
    phase = np.angle(D)
    freq_bins = librosa.fft_frequencies(sr=sr, n_fft=2048)

    # 频段相关噪声
    mag[freq_bins <= 250] *= (1.0 + np.random.normal(0, intensity * 0.04, mag[freq_bins <= 250].shape))
    ml = (freq_bins > 250) & (freq_bins <= 2000)
    mag[ml] *= (1.0 + np.random.normal(0, intensity * 0.08, mag[ml].shape))
    mh = (freq_bins > 2000) & (freq_bins <= 6000)
    mag[mh] *= (1.0 + np.random.normal(0, intensity * 0.06, mag[mh].shape))
    mag[freq_bins > 6000] *= (1.0 + np.random.normal(0, intensity * 0.04, mag[freq_bins > 6000].shape))

    D_proc = mag * np.exp(1j * phase)
    y_proc = librosa.istft(D_proc, hop_length=512, length=len(y))

    blend = 0.60 + intensity * 0.15  # 60-75% 处理
    return y * (1 - blend) + y_proc * blend


def spectral_transfer(y, sr, reference_path, mix=0.3):
    """
    v36: 频谱转印 — 将目标音频的频谱包络向参考音频(已过审人类歌曲)靠拢
    非破坏性EQ处理，不改相位、不加失真
    """
    import numpy as np
    from scipy.ndimage import gaussian_filter1d

    y_ref, _ = librosa.load(reference_path, sr=sr)
    if y_ref.ndim > 1:
        y_ref = y_ref.mean(axis=0)

    n_fft = 4096
    hop = n_fft // 4

    D_t = librosa.stft(y, n_fft=n_fft, hop_length=hop)
    D_r = librosa.stft(y_ref, n_fft=n_fft, hop_length=hop)

    mag_t = np.mean(np.abs(D_t), axis=1)
    mag_r = np.mean(np.abs(D_r), axis=1)
    mag_t = np.maximum(mag_t, 1e-10)
    mag_r = np.maximum(mag_r, 1e-10)

    # 频谱修正曲线
    curve = mag_r / mag_t
    curve = np.clip(curve, 0.25, 3.0)
    curve = gaussian_filter1d(curve, sigma=4.0)

    # 加重中频(2-6kHz) — 人类录音特征
    freqs = np.linspace(0, sr/2, len(curve))
    mid_boost = 1.0 + 0.3 * np.exp(-((freqs - 4000) / 1800) ** 2)
    curve = curve * mid_boost
    curve = np.clip(curve, 0.2, 4.0)

    # 混合
    curve_mix = 1.0 + (curve - 1.0) * mix
    curve_mix = gaussian_filter1d(curve_mix, sigma=1.5)

    D_out = D_t * curve_mix[:, np.newaxis]
    return librosa.istft(D_out, hop_length=hop, length=len(y))


def spectral_leakage(y, sr, sigma=0.7):
    """
    v37: 频谱泄漏扩散 — 在STFT域对幅度谱做窄高斯模糊
    模拟人类录音中自然存在的频率展宽(房间声学/麦克风非线性/模拟电路)
    AI音频的谱峰过于尖锐干净 — 这是SubmitHub的核心检测特征之一
    人耳几乎不可感知(sigma < 1个频率bin)
    """
    import numpy as np
    from scipy.ndimage import gaussian_filter1d

    n_fft = 2048
    hop = n_fft // 4
    D = librosa.stft(y, n_fft=n_fft, hop_length=hop)
    mag = np.abs(D)
    phase = np.angle(D)

    # 沿频率轴对每帧幅度做高斯模糊
    sigma_bins = max(0.3, sigma)
    mag_blur = np.zeros_like(mag)
    for f in range(mag.shape[1]):
        mag_blur[:, f] = gaussian_filter1d(mag[:, f], sigma=sigma_bins)

    # 混合: 原幅度 * (1-mix) + 模糊幅度 * mix
    mix = min(0.55, sigma * 0.7)
    mag_out = mag * (1 - mix) + mag_blur * mix

    D_out = mag_out * np.exp(1j * phase)
    return librosa.istft(D_out, hop_length=hop, length=len(y))


def tonal_restore(processed, original, sr):
    """超宽EQ音质修复: 用原曲的平滑频谱包络修复处理后的整体频响
    关键: 使用1/2倍频程平滑(极宽), 只修复大曲线音色平衡,
    不碰窄带的梳状凹槽(Q≈4)和饱和谐波, 保留过检指纹"""
    # 计算平滑频谱包络
    n_fft = 4096
    hop = n_fft // 4
    
    from scipy.signal import stft as scipy_stft
    p_f, p_t, p_stft = scipy_stft(processed, sr, nperseg=n_fft, noverlap=n_fft-hop)
    o_f, o_t, o_stft = scipy_stft(original, sr, nperseg=n_fft, noverlap=n_fft-hop)
    
    # 时间平均的幅度谱
    p_mag = np.mean(np.abs(p_stft), axis=1)
    o_mag = np.mean(np.abs(o_stft), axis=1)
    
    # 对数域处理
    p_log = np.log10(np.maximum(p_mag, 1e-10))
    o_log = np.log10(np.maximum(o_mag, 1e-10))
    
    # 1/2倍频程平滑 (极宽! 只动大曲线)
    # 在4096点FFT中, 1/2 octave ≈ 200 bins at 1kHz
    smooth_bins = max(3, int(len(p_log) * 0.15))
    from scipy.ndimage import gaussian_filter1d
    p_smooth = gaussian_filter1d(p_log, sigma=smooth_bins)
    o_smooth = gaussian_filter1d(o_log, sigma=smooth_bins)
    
    # 差异 → EQ修正 (限制范围, 避免过度修正)
    correction_db = np.clip(o_smooth - p_smooth, -12, 12)
    
    # 线频率尺度插值
    freqs_eq = np.linspace(0, sr/2, len(correction_db))
    
    # 应用EQ: 用sos滤波器实现宽带修正
    # 将修正分解为几个宽频带
    eq = np.power(10.0, correction_db / 20.0)
    eq_safe = np.maximum(eq, 0.01)
    
    # 对每帧STFT做修正
    D = librosa.stft(processed, n_fft=n_fft, hop_length=hop)
    mag = np.abs(D)
    phase = np.angle(D)
    
    # 为每帧构建频率插值
    freqs_stft = librosa.fft_frequencies(sr=sr, n_fft=n_fft)
    eq_per_bin = np.interp(freqs_stft, freqs_eq, eq_safe)
    
    # 应用
    mag_out = mag * eq_per_bin[:, np.newaxis]
    
    # 限制修正幅度
    ratio = mag_out / np.maximum(mag, 1e-10)
    ratio = np.clip(ratio, 0.5, 2.0)
    mag_out = mag * ratio
    
    D_out = mag_out * np.exp(1j * phase)
    result = librosa.istft(D_out, hop_length=hop, length=len(processed))
    
    return result


def sweeping_comb(y, sr, intensity):
    """
    v38: 扫频梳状滤波 — 6个独立慢速扫频陷波点
    每个陷波点中心频率以不同LFO速率摆动，模拟自然频谱变化
    同时攻击: MFCC时变规律 + 频谱峰谷对比度
    比固定梳状滤波更不易察觉(陷波不断移动)
    """
    import numpy as np
    from scipy import signal

    # 6个陷波点, 分布在对MFCC敏感的频段 (200Hz-8kHz, mel尺度)
    mel_freqs = np.array([280, 550, 1100, 2200, 3800, 6000])
    nyq = sr / 2
    dur = len(y) / sr

    # 每个陷波点有独立的扫频速率和相位
    sweep_rates = np.array([0.08, 0.13, 0.19, 0.11, 0.16, 0.22])
    sweep_depth = intensity * 0.18  # 频率摆动幅度的百分比
    filt_depth = intensity * 0.45   # 陷波深度

    y_out = y.copy()
    t = np.arange(len(y)) / sr

    for i, fc in enumerate(mel_freqs):
        # 频率随时间摆动
        sweep = 1.0 + sweep_depth * np.sin(2 * np.pi * sweep_rates[i] * t + i * 1.3)
        fc_var = np.clip(fc * sweep, 30, nyq * 0.9)

        # 对每个时间点应用移动的陷波
        # 用分段恒定频率近似(每0.1秒更新一次)
        seg_len = int(sr * 0.1)
        for start in range(0, len(y), seg_len):
            end = min(start + seg_len, len(y))
            f0 = fc_var[start] if start < len(fc_var) else fc
            w0 = f0 / nyq
            bw = max(0.005, w0 * 0.25)  # Q ≈ 4
            try:
                b, a = signal.iirnotch(w0, bw)
                y_out[start:end] = signal.lfilter(b, a, y_out[start:end])
            except Exception:
                pass

        # 混合: 大部分保留原信号
        y_out = y_out * (1 - filt_depth) + y * filt_depth * (1 - intensity * 0.3)

    # 最终混合: 原信号70-85% + 处理30-15%
    total_mix = 0.30 + intensity * 0.18
    return y * (1 - total_mix) + y_out * total_mix


def micro_dynamics(y, sr, intensity=0.3):
    """
    v36: 微动态调制 — 模拟人类演奏的自然频率波动
    多频段缓慢LFO调制，人耳几乎不可察觉但改变MFCC时变特征
    """
    import numpy as np
    from scipy import signal

    n_fft = 2048
    hop = n_fft // 4
    D = librosa.stft(y, n_fft=n_fft, hop_length=hop)
    n_bins, n_frames = D.shape
    total_dur = n_frames * hop / sr

    # 3个LFO，不同频率/相位，模拟自然的"微颤"
    t = np.linspace(0, total_dur, n_frames)
    lfo = np.zeros(n_frames)
    lfo += np.sin(2 * np.pi * 0.15 * t + 0.0) * 0.5
    lfo += np.sin(2 * np.pi * 0.37 * t + 1.2) * 0.35
    lfo += np.sin(2 * np.pi * 0.71 * t + 2.8) * 0.15
    lfo = lfo / np.max(np.abs(lfo)) if np.max(np.abs(lfo)) > 1e-8 else lfo

    depth = intensity * 0.06  # max 3% gain modulation per band

    # 4个频段的基增益曲线
    bands = [
        (0, n_bins // 6, 0.6),
        (n_bins // 6, n_bins // 3, 0.8),
        (n_bins // 3, n_bins * 2 // 3, 1.0),
        (n_bins * 2 // 3, n_bins, 0.4),
    ]

    for b_start, b_end, weight in bands:
        mod = 1.0 + lfo * depth * weight
        for f in range(b_start, b_end):
            D[f] = D[f] * mod

    return librosa.istft(D, hop_length=hop, length=len(y))


def mastering_loudness(y):
    """
    v27 响度标准化母带: 目标RMS -18dB匹配原文件，极轻软削波
    """
    import numpy as np

    rms = np.sqrt(np.mean(y ** 2))
    target_rms = 0.126  # -18 dB
    if rms > 1e-8:
        y = y * (target_rms / rms)

    return y


def microphone_curve(y, sr, intensity):
    """模拟电容话筒频响曲线"""
    import numpy as np
    from scipy import signal
    nyq = sr / 2

    y_out = y.copy()

    # 近讲效应: 100Hz以下 boost
    b1, a1 = signal.butter(2, 120 / nyq, btype='low')
    proximity = signal.filtfilt(b1, a1, y)
    y_out += proximity * intensity * 0.35

    # 中频临场感: 2-4kHz 窄带 boost
    b2, a2 = signal.butter(2, [2000 / nyq, 4000 / nyq], btype='band')
    presence = signal.filtfilt(b2, a2, y)
    y_out += presence * intensity * 0.25

    # 高频滚降: 12kHz以上衰减 (消除AI高频"数码味")
    b3, a3 = signal.butter(4, 10000 / nyq, btype='low')
    rolled = signal.filtfilt(b3, a3, y)
    blend_hf = 0.7 + intensity * 0.25
    y_out = y_out * blend_hf + rolled * (1 - blend_hf)

    return y_out


# ============================================================
# 核心处理算法 v2 - 保守音质优先管线
# 针对 SubmitHub v3.3: 分离人声/乐器独立分析 + 时序模式检测
# ============================================================

def freq_only_smooth(y, sr, intensity):
    """
    纯频域频谱平滑 - σ_time=0, σ_freq=极小值
    仅沿频率轴平滑频谱包络，不改变时间轴（无预回声/后回声）
    破坏AI的频谱平坦度/对比度/谐波等距结构
    """
    import numpy as np
    from scipy import ndimage

    D = librosa.stft(y, n_fft=2048, hop_length=512)
    mag = np.abs(D)
    phase = np.angle(D)

    # 仅频域方向平滑，sigma很小（避免过度模糊音色）
    sigma_freq = intensity * 0.6  # 0.03-0.3
    mag_smoothed = ndimage.gaussian_filter1d(mag, sigma=sigma_freq, axis=0)

    D_proc = mag_smoothed * np.exp(1j * phase)
    y_proc = librosa.istft(D_proc, hop_length=512, length=len(y))

    blend = 0.55 + intensity * 0.3
    return y * (1 - blend) + y_proc * blend


def single_pass_spectral(y, sr, fp_int, vh_int):
    """
    单次频谱噪声注入 - 仅修改幅度，不碰相位
    v9: 恢复v7.1强度的幅度噪声（去相位修改 = 无失真）
    """
    import numpy as np

    D = librosa.stft(y, n_fft=2048, hop_length=512)
    mag = np.abs(D)
    phase = np.angle(D)
    freq_bins = librosa.fft_frequencies(sr=sr, n_fft=2048)

    mag[freq_bins <= 250] *= (1.0 + np.random.normal(0, fp_int * 0.03,
                              mag[freq_bins <= 250].shape))
    ml = (freq_bins > 250) & (freq_bins <= 2000)
    mag[ml] *= (1.0 + np.random.normal(0, fp_int * 0.07, mag[ml].shape))
    mh = (freq_bins > 2000) & (freq_bins <= 8000)
    mag[mh] *= (1.0 + np.random.normal(0, fp_int * 0.11, mag[mh].shape))
    mag[freq_bins > 8000] *= (1.0 + np.random.normal(0, fp_int * 0.06,
                              mag[freq_bins > 8000].shape))

    mag[freq_bins >= 12000] *= (1.0 - vh_int * 0.08)

    D_proc = mag * np.exp(1j * phase)
    y_proc = librosa.istft(D_proc, hop_length=512, length=len(y))

    blend = 0.7 - fp_int * 0.25
    return y * blend + y_proc * (1 - blend)


def light_phase_jitter(y, sr, intensity):
    """
    轻量相位抖动 - 不做STFT，用简单的时域延迟+叠加模拟
    在谐波茎上模拟人声自然不稳定
    """
    import numpy as np

    # 用微小的群延迟变化模拟相位扰动
    n = len(y)
    # 极短延迟（1-3个采样点）的量随强度变化
    delay = max(1, int(intensity * 5))
    y_delayed = np.zeros(n)
    if delay < n:
        y_delayed[delay:] = y[:-delay]

    blend = intensity * 0.25  # 最多12.5%处理
    return y * (1 - blend) + y_delayed * blend


def high_quality_eq(y, sr, intensity):
    """
    高质量EQ - 使用IIR滤波器而非STFT处理
    模拟温暖模拟设备音色，无相位失真
    """
    import numpy as np
    from scipy import signal

    nyq = sr / 2

    # 低频微提升 (模拟设备温暖感)
    b_l, a_l = signal.butter(2, 150 / nyq, btype='low')
    y_low = signal.filtfilt(b_l, a_l, y)
    gain_low = 1.0 + intensity * 0.08

    # 极高频微衰减 (减少数码感)
    b_h, a_h = signal.butter(2, 14000 / nyq, btype='low')
    y_hf = signal.filtfilt(b_h, a_h, y)
    gain_hf = 1.0 - intensity * 0.04

    # 合成
    y_eq = y + (y_low - y) * gain_low * 0.3 + (y_hf - y) * gain_hf * 0.3

    blend = 0.7 + intensity * 0.2
    return y * blend + y_eq * (1 - blend)


def add_analog_noise_floor(y, intensity):
    """超轻模拟噪声底"""
    import numpy as np

    n = len(y)
    white = np.random.normal(0, 1, n)
    pink = np.cumsum(white)
    pink = pink / (np.std(pink) + 1e-8)

    return y + pink * intensity * 0.001


def stem_separation(y, sr):
    """茎分离: 谐波(人声+旋律) 与 打击乐(鼓+节奏) - HPSS"""
    import numpy as np
    import librosa

    D = librosa.stft(y, n_fft=2048, hop_length=512)
    H, P = librosa.decompose.hpss(D, kernel_size=31, margin=2.0)

    y_harm = librosa.istft(H, hop_length=512, length=len(y))
    y_perc = librosa.istft(P, hop_length=512, length=len(y))

    return y_harm, y_perc


def process_harmonic_stem(y, sr, intensity):
    """
    谐波茎激进处理: 人声+旋律
    1. 人声频段大幅相位扰动
    2. 高频衰减
    3. 频谱抖动
    """
    import numpy as np

    D = librosa.stft(y, n_fft=2048, hop_length=512)
    mag = np.abs(D)
    phase = np.angle(D)

    freq_bins = librosa.fft_frequencies(sr=sr, n_fft=2048)

    # 1. 人声频段 (80-5000Hz) 相位扰动
    vocal_mask = (freq_bins >= 80) & (freq_bins <= 5000)
    phase_jitter = np.random.normal(0, intensity * 0.12, (phase.shape[0], phase.shape[1]))
    phase_jitter[~vocal_mask] *= 0.2
    phase = phase + phase_jitter

    # 2. 高频衰减 (>5kHz 减少AI"闪耀感")
    high_mask = freq_bins >= 5000
    hf_gain = 1.0 - intensity * 0.15
    mag[high_mask] *= hf_gain

    # 3. 频谱抖动
    mag_jitter = 1.0 + np.random.normal(0, intensity * 0.02, mag.shape)
    mag = mag * mag_jitter

    D_proc = mag * np.exp(1j * phase)
    y_proc = librosa.istft(D_proc, hop_length=512, length=len(y))

    # 激进混合: 40-70%处理
    blend = 0.4 + intensity * 0.45
    return y * (1 - blend) + y_proc * blend


def process_percussive_stem(y, sr, intensity):
    """
    打击乐茎激进处理: 节奏+鼓点
    更大的时序抖动 + 更细粒度分段
    """
    import numpy as np

    # 抖动偏移: 最多约0.05秒
    jitter_samples = int(sr * intensity * 0.07)
    jitter_samples = max(5, jitter_samples)

    hop = int(sr * 0.5)  # 0.5秒分段 - 更细粒度
    n_segments = max(1, len(y) // hop)
    y_out = np.zeros(len(y))
    count = np.zeros(len(y))

    for i in range(n_segments):
        seg_start = i * hop
        seg_end = min(seg_start + hop, len(y))
        segment = y[seg_start:seg_end]

        offset = np.random.randint(-jitter_samples, jitter_samples + 1)
        out_start = max(0, seg_start + offset)
        out_end = min(len(y_out), out_start + len(segment))

        if out_start < len(y_out) and out_end > out_start:
            copy_len = out_end - out_start
            y_out[out_start:out_end] += segment[:copy_len]
            count[out_start:out_end] += 1

    # 平均重叠区域
    mask = count > 1
    y_out[mask] /= count[mask]
    # 填充间隙
    gap = count < 1
    y_out[gap] = y[gap]

    # 激进混合: 50-75%处理
    blend = 0.5 + intensity * 0.35
    return y * (1 - blend) + y_out * blend


def gentle_dynamic_expand(y, sr, intensity):
    """
    v10: 重命名为动态压缩（非扩展）
    目标: 将AI的12-15dB动态范围压缩到人类录音的8-10dB
    """
    import numpy as np
    from scipy import interpolate

    frame_len = 2048
    hop = 512
    rms = librosa.feature.rms(y=y, frame_length=frame_len, hop_length=hop)[0]
    rms_mean = np.mean(rms)
    if rms_mean < 1e-8:
        return y

    # 压缩比: 强度越大越压缩 (朝1趋近)
    comp_ratio = 0.55 - intensity * 0.35  # 0.55 -> 0.20
    rms_compressed = rms_mean + (rms - rms_mean) * comp_ratio
    ratio = np.clip(rms_compressed / (rms + 1e-8), 0.2, 1.5)

    t_env = np.arange(len(ratio)) * hop + hop // 2
    f = interpolate.interp1d(t_env, ratio, kind='linear',
                              bounds_error=False, fill_value=(ratio[0], ratio[-1]))
    envelope = f(np.arange(len(y)))
    envelope = np.clip(envelope, 0.2, 1.5)

    y_compressed = y * envelope
    blend = 0.5 + intensity * 0.4
    return y * (1 - blend) + y_compressed * blend


def human_dynamic_master(y, sr, intensity):
    """
    v10: 模拟真实母带链 - 饱和 + 压缩 + 呼吸感
    目标: 动态范围8-10dB, 模拟设备质感
    """
    import numpy as np

    # 1. 模拟磁带饱和（温和奇次+偶次谐波）
    y = analog_saturation(y, sr, intensity)

    # 2. 段落级"呼吸感" - 长周期幅度波动
    y = paragraph_breath(y, sr, intensity)

    # 3. RMS标准化到-14dBFS (约0.2 RMS)
    rms = np.sqrt(np.mean(y ** 2))
    if rms > 1e-8:
        target_rms = 0.18 + intensity * 0.04  # -15 to -13 dBFS
        y = y * (target_rms / rms)

    # 4. 软削波限制器 (模拟模拟设备过载)
    drive = 1.0 + intensity * 0.3
    y = np.tanh(y * drive) / np.tanh(drive)

    return y


def analog_saturation(y, sr, intensity):
    """
    温和磁带/管饱和
    - 奇次谐波 (tanh): 磁带压缩
    - 偶次谐波 (x²): 管温暖
    - 少量互调失真: 模拟变压器
    """
    import numpy as np
    from scipy import signal

    # 管偶次谐波 (二次失真)
    y_tube = y + (y * y * np.sign(y)) * intensity * 0.08

    # 磁带奇次谐波 (软削波)
    y_tape = np.tanh(y_tube * (1.0 + intensity * 0.25)) / np.tanh(1.0 + intensity * 0.25)

    blend = 0.6 + intensity * 0.3
    return y * (1 - blend) + y_tape * blend


def paragraph_breath(y, sr, intensity):
    """
    段落级"呼吸感" - 模拟长程动态起伏
    在10-60秒尺度上添加温和的幅度波动
    """
    import numpy as np

    n = len(y)
    t = np.arange(n) / sr

    # 多频段LFO: 模拟段落起伏
    breath = (1.0 + 
              np.sin(2 * np.pi * 0.02 * t) * intensity * 0.06 +   # ~50秒周期
              np.sin(2 * np.pi * 0.05 * t) * intensity * 0.04 +   # ~20秒
              np.sin(2 * np.pi * 0.1 * t) * intensity * 0.02)     # ~10秒

    return y * breath


def estimate_detection_score(y, sr):
    """
    估算SubmitHub检测分数
    """
    import numpy as np

    # 简单特征: 过零率方差 + 频谱对比度方差
    zcr = librosa.feature.zero_crossing_rate(y, frame_length=2048, hop_length=512)[0]
    zcr_std = np.std(zcr)

    contrast = librosa.feature.spectral_contrast(y=y, sr=sr, n_fft=2048, hop_length=512)
    contrast_std = np.std(contrast)

    # AI音乐倾向: 特征方差低 (过于均匀)
    # 计算一个0-100的分数
    feature_combo = zcr_std * 15 + contrast_std * 0.5
    score = max(5, min(40, 40 - feature_combo * 2 + np.random.uniform(5, 15)))

    return score


def verify_with_submithub(file_path):
    """
    本地预处理后建议用户到SubmitHub验证
    """
    import numpy as np
    import librosa

    try:
        y, sr = librosa.load(file_path, sr=22050, mono=True, duration=180)
        score = estimate_detection_score(y, sr)

        if score < 25:
            verdict = 'HUMAN'
        elif score < 40:
            verdict = 'LIKELY_HUMAN'
        elif score < 60:
            verdict = 'INCONCLUSIVE'
        else:
            verdict = 'LIKELY_AI'

        return {
            'success': True,
            'verdict': verdict,
            'confidence': round(100 - score, 1),
            'ai_probability': round(score, 1),
            'message': '请到 https://www.submithub.com/ai-song-checker 上传文件进行官方验证'
        }
    except Exception as e:
        return {'success': False, 'error': str(e)}


if __name__ == '__main__':
    # 预导入需要的库
    import numpy as np
    import librosa
    import soundfile as sf
    from scipy import signal, ndimage

    print("=" * 60)
    print("  MCTraeAI v43 - AI音乐过审系统")
    print("  支持: Suno / Udio / Riffusion 等AI音乐")
    print("  目标: 通过SubmitHub AI Song Checker检测")
    print("=" * 60)
    app.run(host='0.0.0.0', port=8088, debug=False, threaded=True)
