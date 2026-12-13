# HP Laptop 14-dk0xxx (Realtek ALC236, 103c:85e0) — Windows APO Audit & PipeWire DSP Export

> **Switching to Linux / Briefing a Linux AI?** Read [docs/LINUX_HANDOFF_ANALYSIS.md](docs/LINUX_HANDOFF_ANALYSIS.md) for the complete technical handoff: full 4-APO audit, 19-band PEQ table, 31-band 1/3-octave response, headroom/limiter behavior, and Linux PipeWire/EasyEffects deployment & speaker-only isolation playbook.

## 1. Audited Windows APO Chain

- **Laptop**: HP Laptop 14-dk0xxx
- **Codec / Subsystem**: `HDAUDIO\FUNC_01&VEN_10EC&DEV_0236&SUBSYS_103C85E0&REV_1000` (Realtek ALC236, `103c:85e0`)
- **Active Endpoint**: `Speaker (Realtek(R) Audio)` (`{a9189f18-4ad8-433a-9152-e3fc7825593b}`), 48000 Hz stereo 32-bit float mix format

| Stage | APO Name | CLSID | Binary | Active Effects (`GetEffectsList`) |
| :--- | :--- | :--- | :--- | :--- |
| SFX | `RtkAPOSFX` | `{DA2C9ECE-7418-4906-B4FA-0A00B3EB88AA}` | `RltkAPOU64.dll` | None (pass-through) |
| MFX | `RtkAPOMFX` | `{A296D363-EE83-4af9-9BE7-729C1296150A}` | `RltkAPOU64.dll` | `AUDIO_EFFECT_TYPE_EQUALIZER` (`{6F64ADC3-...}`) |
| EFX | `SEAPOEFX` | `{8F3540DF-18B0-4943-B916-D4A79801587D}` | `SEAPO64.dll` -> `SEHDRA64.dll` | `AUDIO_EFFECT_TYPE_SPEAKER_COMPENSATION` (`{6F64ADCC-...}`), `AUDIO_EFFECT_TYPE_DYNAMIC_RANGE_COMPRESSION` (`{6F64ADCD-...}`) |
| EFX (2) | `RtkAPOEFX` | `{A29EB043-6CE2-4ee2-B38C-F58719E0D88F}` | `RltkAPOU64.dll` | None (pass-through) |

### Active Preset Source
- **SEAPO Preset Archive**: `C:\Windows\System32\SEAPODAT.HDAUDIO.FUNC_01&VEN_10EC&DEV_0236.zip`
- **Entry**: `6/0/EFX/AnyOutput/AnyContent/Preset.bin` (`SEHDRA` engine, SHA-256 `aad0a9ff82ea1cf27b56caf0a0f8b40d2089472cc6b0b643acd99766d4fcab6f`), verified identical to live registry parameters in `HKLM\SOFTWARE\SoundResearch\APO\HDAUDIO\FUNC_01&VEN_10EC&DEV_0236\0\EFX\SEHDRA\AnyOutput\GlobalProfile\AnyContent`.
- **Realtek 10-Band EQ (`FxProperties` `{4b361010-...},6`)**: `[-3.6, 0.0, +4.2, +5.3, +5.9, +5.3, +2.5, +2.0, +1.0, +0.5]` dB at `[31, 62, 125, 250, 500, 1k, 2k, 4k, 8k, 16k]` Hz.

---

## 2. Extracted Frequency Response Summary (48 kHz)

Measured via `-26.02 dBFS` (`0.05`) impulse response extraction; linearity verified against `-40 dBFS` (`0.01`) with max sample delta `2.742e-06` and tail RMS `2.384e-07` after 4096 samples.

| Freq (Hz) | SEHDRA Raw (dB) | SEHDRA Norm (dB) | RtkAPOMFX Raw (dB) | Combined Raw (dB) |
| ---: | ---: | ---: | ---: | ---: |
| 31.5 | -72.29 | -85.21 | -0.48 | -84.79 |
| 63 | -49.99 | -62.90 | +2.73 | -47.56 |
| 125 | -20.70 | -33.62 | +6.21 | -14.50 |
| 250 | +5.74 | -7.18 | +7.42 | +13.15 |
| 315 | +8.05 | -4.87 | +7.27 | +15.32 |
| 500 | +5.51 | -7.41 | +7.86 | +13.37 |
| 800 | -0.83 | -13.74 | +7.18 | +6.36 |
| 1000 | +4.87 | -8.05 | +7.24 | +12.11 |
| 1600 | +10.77 | -2.15 | +5.58 | +16.35 |
| 2500 | +11.84 | -1.08 | +4.42 | +16.26 |
| 3150 | +12.23 | -0.68 | +3.86 | +16.09 |
| 4000 | +12.09 | -0.82 | +3.61 | +15.71 |
| 8000 | +3.88 | -9.04 | +2.19 | +6.07 |
| 16000 | +8.62 | -4.29 | +0.83 | +9.45 |
| 20000 | -53.85 | -66.77 | +0.48 | -53.37 |

- **Normalization Offsets** (to keep peak spectrum at `-0.5 dB` and prevent digital clipping in PipeWire):
  - `SEHDRA` (`hp_14dk0xxx_sehdra_speaker_48k_norm.wav`): `-12.92 dB`
  - `RtkAPOMFX` (`hp_14dk0xxx_rtk_eq_48k_norm.wav`): `-8.36 dB`
  - `Combined` (`hp_14dk0xxx_combined_rtk_sehdra_48k_norm.wav`): `-17.02 dB`

---

## 3. Linux PipeWire Deployment

### Option A: Native PipeWire Convolver (Recommended — Exact Windows Speaker DSP)

1. Copy the normalized IR and config to your PipeWire user directory:
   ```bash
   mkdir -p ~/.config/pipewire/ir ~/.config/pipewire/pipewire.conf.d
   cp output/hp_14dk0xxx_sehdra_speaker_48k_norm.wav ~/.config/pipewire/ir/
   cp pipewire/99-hp-14dk0xxx-speaker-convolver.conf ~/.config/pipewire/pipewire.conf.d/
   sed -i "s|/home/<USER>|$HOME|g" ~/.config/pipewire/pipewire.conf.d/99-hp-14dk0xxx-speaker-convolver.conf
   ```
   *(Optional: If you want the Realtek 10-band EQ included as well, copy `output/hp_14dk0xxx_combined_rtk_sehdra_48k_norm.wav` and update `filename` in the `.conf`.)*

2. Lock playback strictly to the internal ALC236 analog sink (recommended so headphones/Bluetooth are unaffected):
   ```bash
   wpctl status
   # Find the ALC236 node name via: pw-cli list-objects Node | grep -B1 -A2 "analog-stereo"
   ```
   Uncomment and set `target.object = "alsa_output.pci-0000_03_00.6.analog-stereo"` (exact node name on your system) in `playback.props`.

3. Restart PipeWire & verify:
   ```bash
   systemctl --user restart pipewire pipewire-pulse wireplumber
   wpctl status
   ```
   Select **HP 14-dk0xxx Speaker DSP (SEHDRA)** as your default sink (or route streams to it).

### Option B: Lightweight Pure-Biquad PEQ (Lowest CPU/RAM)

If you want zero convolver FFT overhead on low-spec/battery runs:
```bash
mkdir -p ~/.config/pipewire/pipewire.conf.d
cp pipewire/99-hp-14dk0xxx-speaker-peq.conf ~/.config/pipewire/pipewire.conf.d/
systemctl --user restart pipewire pipewire-pulse wireplumber
```

### Option C: EasyEffects (Automatic Speaker vs Headphone Switching + Loudness Recovery)

1. Open **EasyEffects** -> **Output** -> **Add Effect** -> **Convolver** -> load `output/hp_14dk0xxx_sehdra_speaker_48k_norm.wav` (or import `output/hp_14dk0xxx_sehdra_peq.txt` into the **Equalizer** plugin).
2. Enable **Autoloading** in EasyEffects so this preset activates only for the **Internal Speaker** port and switches to a flat preset when **Headphones** are plugged in.
3. **Restoring Windows Loudness**: Windows compensates for the `-12.92 dB` headroom using SEHDRA's multiband compressor and `-1 dBFS` limiter. In EasyEffects, place a **Limiter** (`Threshold: -1.0 dB`) or **Compressor** after the Convolver if you need higher perceived loudness without clipping.

---

## 4. Reproducing Extraction & Running Tests (Windows)

```powershell
python -m unittest discover -s tests -v
python src/extract_apo_ir.py
```
