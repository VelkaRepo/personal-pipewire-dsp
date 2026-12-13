"""Audio DSP utilities: 32-bit float WAV output, DFT analysis, normalization, and PEQ export."""

from __future__ import annotations

import math
import struct
from pathlib import Path
from typing import Any


def write_wav_float32(
    path: Path, left: list[float], right: list[float], sample_rate: int = 48000
) -> None:
    """Write a stereo 32-bit IEEE float RIFF WAVE file (wFormatTag=3) for PipeWire convolver."""
    if len(left) != len(right):
        raise ValueError(f"Channel length mismatch: L={len(left)} vs R={len(right)}")
    if not left:
        raise ValueError("Cannot write an empty WAV file")
    if sample_rate <= 0:
        raise ValueError(f"Invalid sample rate: {sample_rate}")

    num_frames = len(left)
    num_channels = 2
    bits_per_sample = 32
    block_align = num_channels * (bits_per_sample // 8)
    byte_rate = sample_rate * block_align
    data_size = num_frames * block_align

    # RIFF payload: "WAVE" (4) + "fmt " (8+18) + "fact" (8+4) + "data" (8+data_size)
    riff_size = 4 + 26 + 12 + 8 + data_size

    interleaved = bytearray(data_size)
    try:
        for idx, (s_l, s_r) in enumerate(zip(left, right)):
            struct.pack_into("<ff", interleaved, idx * 8, float(s_l), float(s_r))
    except struct.error as exc:
        raise ValueError(f"Invalid float sample while packing WAV: {exc}") from exc

    header = bytearray()
    header.extend(struct.pack("<4sI4s", b"RIFF", riff_size, b"WAVE"))
    header.extend(
        struct.pack(
            "<4sIHHIIHHH",
            b"fmt ",
            18,
            3,  # WAVE_FORMAT_IEEE_FLOAT
            num_channels,
            sample_rate,
            byte_rate,
            block_align,
            bits_per_sample,
            0,
        )
    )
    header.extend(struct.pack("<4sII", b"fact", 4, num_frames))
    header.extend(struct.pack("<4sI", b"data", data_size))

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as handle:
            handle.write(header)
            handle.write(interleaved)
    except OSError as exc:
        raise RuntimeError(f"Failed writing WAV to {path}: {exc}") from exc


def compute_dft_response_db(
    ir: list[float], sample_rate: int, freqs: list[float]
) -> list[float]:
    """Compute exact magnitude response in dB of an impulse response at given frequencies."""
    if not ir:
        raise ValueError("Impulse response must not be empty")
    if sample_rate <= 0:
        raise ValueError(f"Invalid sample rate: {sample_rate}")

    two_pi_over_sr = 2.0 * math.pi / float(sample_rate)
    out_db: list[float] = []
    for freq in freqs:
        omega = two_pi_over_sr * float(freq)
        re = 0.0
        im = 0.0
        for n, sample in enumerate(ir):
            angle = omega * n
            re += sample * math.cos(angle)
            im -= sample * math.sin(angle)
        mag = math.hypot(re, im)
        out_db.append(20.0 * math.log10(max(1e-12, mag)))
    return out_db


def log_spaced_frequencies(f_min: float = 20.0, f_max: float = 20000.0, count: int = 200) -> list[float]:
    """Generate logarithmically spaced frequencies between f_min and f_max."""
    if count < 2 or f_min <= 0 or f_max <= f_min:
        raise ValueError("Invalid log-frequency grid specification")
    log_min = math.log10(f_min)
    log_max = math.log10(f_max)
    step = (log_max - log_min) / float(count - 1)
    return [10.0 ** (log_min + i * step) for i in range(count)]


def normalize_ir_peak_spectrum(
    left: list[float],
    right: list[float],
    sample_rate: int = 48000,
    target_peak_db: float = -0.5,
) -> tuple[list[float], list[float], float]:
    """Scale stereo IR so peak frequency-domain magnitude across 20 Hz-20 kHz equals target_peak_db."""
    if len(left) != len(right) or not left:
        raise ValueError("Stereo IR channels must be non-empty and equal length")

    grid = log_spaced_frequencies(20.0, min(20000.0, sample_rate * 0.45), 200)
    resp_l = compute_dft_response_db(left, sample_rate, grid)
    resp_r = compute_dft_response_db(right, sample_rate, grid)
    peak_db = max(max(resp_l), max(resp_r))

    gain_offset_db = target_peak_db - peak_db
    scale = 10.0 ** (gain_offset_db / 20.0)
    return ([x * scale for x in left], [x * scale for x in right], round(gain_offset_db, 4))


def export_equalizer_apo_txt(
    path: Path, eq_params: dict[str, Any], preamp_db: float
) -> None:
    """Export decoded SEHDRA EQ parameters in EqualizerAPO / EasyEffects text format."""
    lines = [
        "# HP Laptop 14-dk0xxx (Realtek ALC236, 103c:85e0) - SEHDRA Speaker PEQ",
        f"Preamp: {preamp_db:.2f} dB",
    ]
    hpf = eq_params.get("hpf", {})
    if hpf.get("enabled") and float(hpf.get("freq_hz", 0.0)) > 0.0:
        lines.append(f"Filter: ON HP Fc {float(hpf['freq_hz']):.2f} Hz")

    for band in eq_params.get("peq_bands", []):
        lines.append(
            f"Filter: ON PK Fc {float(band['freq_hz']):.2f} Hz "
            f"Gain {float(band['gain_db']):.2f} dB Q {float(band['q']):.3f}"
        )

    for band in eq_params.get("extra_peq", []):
        if band.get("enabled"):
            lines.append(
                f"Filter: ON PK Fc {float(band['freq_hz']):.2f} Hz "
                f"Gain {float(band['gain_db']):.2f} dB Q {float(band['q']):.3f}"
            )

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(f"Failed writing EqualizerAPO preset to {path}: {exc}") from exc
