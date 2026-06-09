"""v44: 分轨处理 - 精准打击合成器指纹，保护人声/鼓音质
用法: python process_stems.py
输出: D:\Share\v44_风停旧站台_stems.wav
"""
import numpy as np
import soundfile as sf
import os, sys, time

# 导入app.py中的处理函数
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from app import (
    analog_tape_strong, spectral_comb_v2, fullband_saturation_v3,
    add_analog_noise_floor, mastering_loudness
)

STEMMS_DIR = r"D:\Share\风停旧站台-分轨"
OUTPUT = r"D:\Share\v44_风停旧站台.wav"

# 各轨处理策略 (强度: 0=不动, 1=满)
PLAN = {
    "Lead Vocals":     {"tape": 0.0,  "comb": 0.0,  "sat": 0.0,   "noise": 0.0},
    "Backing Vocals":  {"tape": 0.10, "comb": 0.0,  "sat": 0.10,  "noise": 0.05},
    "Drums":           {"tape": 0.05, "comb": 0.0,  "sat": 0.15,  "noise": 0.1},
    "Percussion":      {"tape": 0.05, "comb": 0.0,  "sat": 0.15,  "noise": 0.1},
    "Bass":            {"tape": 0.25, "comb": 0.1,  "sat": 0.35,  "noise": 0.15},
    "Guitar":          {"tape": 0.40, "comb": 0.4,  "sat": 0.45,  "noise": 0.2},
    "Keyboard":        {"tape": 0.70, "comb": 0.9,  "sat": 0.70,  "noise": 0.3},
    "Synth":           {"tape": 0.70, "comb": 0.9,  "sat": 0.70,  "noise": 0.3},
}

print("=" * 60)
print("  v44 分轨处理 - 精准打击")
print("=" * 60)

t0 = time.time()
mix = None
sr = None

for stem_name, cfg in PLAN.items():
    path = os.path.join(STEMMS_DIR, f"{stem_name}.wav")
    if not os.path.exists(path):
        print(f"  [跳过] {stem_name} - 文件不存在")
        continue
    
    y_stem, stem_sr = sf.read(path)
    if sr is None:
        sr = stem_sr
        mix = np.zeros_like(y_stem)
    
    y = y_stem.T if y_stem.ndim == 2 else y_stem[np.newaxis, :]
    n_ch = y.shape[0]
    y_out = np.copy(y)
    
    desc = []
    
    # Tape
    if cfg["tape"] > 0.001:
        for ch in range(n_ch):
            y_out[ch] = analog_tape_strong(y_out[ch], sr, cfg["tape"])
        desc.append(f"磁带{cfg['tape']:.0%}")
    
    # Comb
    if cfg["comb"] > 0.001:
        for ch in range(n_ch):
            y_out[ch] = spectral_comb_v2(y_out[ch], sr, cfg["comb"])
        desc.append(f"梳状{cfg['comb']:.0%}")
    
    # Saturation
    if cfg["sat"] > 0.001:
        for ch in range(n_ch):
            y_out[ch] = fullband_saturation_v3(y_out[ch], cfg["sat"])
        desc.append(f"饱和{cfg['sat']:.0%}")
    
    # Noise
    if cfg["noise"] > 0.001:
        for ch in range(n_ch):
            y_out[ch] = add_analog_noise_floor(y_out[ch], cfg["noise"])
        desc.append(f"噪声{cfg['noise']:.0%}")
    
    tag = ",".join(desc) if desc else "原轨(不动)"
    print(f"  [{tag}] {stem_name}")
    
    # 加到混音
    out_2d = y_out.T if y_out.shape[0] == n_ch else y_out[0]
    mix += out_2d

# Master
print("  母带处理...")
mix /= np.max(np.abs(mix)) * 0.98
mix_out = mix.T if mix.ndim == 2 else mix
for ch in range(mix_out.shape[0]):
    mix_out[ch] = mastering_loudness(mix_out[ch])

# 保存
sf.write(OUTPUT, mix_out.T if mix_out.shape[0] > 1 else mix_out[0], sr)
elapsed = time.time() - t0
print(f"\n  ✓ 完成 ({elapsed:.1f}s) → {OUTPUT}")
