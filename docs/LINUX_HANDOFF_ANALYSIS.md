# HP Laptop 14-dk0xxx (Realtek ALC236, `103c:85e0`) — Complete Windows Audio DSP Audit & Linux AI Handoff

> **Target Audience**: AI coding / system-administration assistants operating on Dion's Linux installation (Arch/Debian/Ubuntu/Fedora/Kali) using PipeWire + WirePlumber.
> **Purpose**: This document transfers 100% of the hardware, registry, binary preset, impulse-response extraction, frequency-response, and headroom analysis performed on Windows 11 so you do not have to re-audit Windows or guess speaker EQ parameters.

---

## 1. Executive Handoff Context (For Linux AI Agents)

- **Hardware**: HP Laptop 14-dk0xxx
- **Audio Codec**: Realtek ALC236 (`HDAUDIO\FUNC_01&VEN_10EC&DEV_0236&SUBSYS_103C85E0&REV_1000\5&467255C&0&0001`), PCI/HDA Subsystem ID `103c:85e0`
- **Windows Active Render Endpoint**: `Speaker (Realtek(R) Audio)` (`{a9189f18-4ad8-433a-9152-e3fc7825593b}`)
- **Native Mix Format**: `48000 Hz`, 2 channels (`FL FR`), 32-bit IEEE float
- **Why This Repo Exists**: Bare-metal Linux (`snd_hda_intel` / `alc236`) lacks HP/Realtek/Sound Research user-mode APOs, making the laptop's small internal speakers sound hollow, boxy around 700–900 Hz, and overly muddy/overdriven in sub-bass (< 200 Hz). This repository contains the exact linear speaker-compensation impulse responses (IRs), decoded parametric EQ (PEQ) parameters, and ready-to-use PipeWire `filter-chain` configurations extracted directly from the active Windows DSP DLLs.

### Immediate Objective on Linux
1. Inspect Dion's live PipeWire/WirePlumber audio graph (`wpctl status`, `pw-cli list-objects Node`).
2. Deploy **either** the PipeWire `convolver` (`pipewire/99-hp-14dk0xxx-speaker-convolver.conf` + `output/hp_14dk0xxx_sehdra_speaker_48k_norm.wav`), the lightweight biquad PEQ (`pipewire/99-hp-14dk0xxx-speaker-peq.conf`), **or** EasyEffects (`output/hp_14dk0xxx_sehdra_speaker_48k_norm.wav` / `output/hp_14dk0xxx_sehdra_peq.txt`).
3. **CRITICAL**: Isolate the speaker DSP so it **ONLY** processes the internal speaker output—**NEVER** apply it to wired headphones (`3.5mm` jack), HDMI, or Bluetooth devices.

---

## 2. Complete Windows Audio Stack Audit

### 2.1 Driver & Component Inventory
- **Base HDA Driver**: Realtek High Definition Audio `6.0.9369.1` (`oem40.inf`, section `IntcAzAudModel.NTamd64`, matching `HDAUDIO\FUNC_01&VEN_10EC&DEV_0236&SUBSYS_103C85E0`)
- **HP Extension INFs**: `hdx_hpext_srold_rtkold.inf` (sets `PKEY_SEAPO_IsSupported = 1`), `hdx_hpext_hsa.inf`
- **Active Audio Services on Windows**: `RtkAudioUniversalService`, `SECOMNService` (Sound Research SECOMN Service), `Audiosrv`, `AudioEndpointBuilder`

### 2.2 Active APO Chain (`FxProperties` + `IAudioSystemEffects2::GetEffectsList`)
Verified live via COM instantiation and `IAudioSystemEffects2::GetEffectsList` against the Speaker endpoint `FxProperties` (`HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render\{a9189f18-4ad8-433a-9152-e3fc7825593b}\FxProperties`):

| Stage | APO Name | CLSID | Backing Binary | `GetEffectsList` Active Effects | Runtime Behavior |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **SFX** | `RtkAPOSFX` | `{DA2C9ECE-7418-4906-B4FA-0A00B3EB88AA}` | `RltkAPOU64.dll` | `[]` (0 effects) | Bit-exact pass-through |
| **MFX** | `RtkAPOMFX` | `{A296D363-EE83-4af9-9BE7-729C1296150A}` | `RltkAPOU64.dll` | `AUDIO_EFFECT_TYPE_EQUALIZER` (`{6F64ADC3-8211-11E2-8C70-2C27D7F001FA}`) | Applies 10-band graphic EQ |
| **EFX (1)** | `SEAPOEFX` | `{8F3540DF-18B0-4943-B916-D4A79801587D}` | `SEAPO64.dll` -> `SEHDRA64.dll` (Sound Research Corp.) | `AUDIO_EFFECT_TYPE_SPEAKER_COMPENSATION` (`{6F64ADCC-...}`), `AUDIO_EFFECT_TYPE_DYNAMIC_RANGE_COMPRESSION` (`{6F64ADCD-...}`) | Main HP speaker EQ + FIR + HPF + multiband DRC + limiter |
| **EFX (2)** | `RtkAPOEFX` | `{A29EB043-6CE2-4ee2-B38C-F58719E0D88F}` | `RltkAPOU64.dll` | `[]` (0 effects) | Bit-exact pass-through |

### 2.3 Active Sound Research Preset Source
Read from `HKLM\SOFTWARE\SoundResearch\APO\HDAUDIO\FUNC_01&VEN_10EC&DEV_0236\0\EFX`:
- **`IOConfig`**: `AnyOutput`
- **`ContentType`**: `AnyContent`
- **`PresetZipPath`**: `C:\WINDOWS\System32\SEAPODAT.HDAUDIO.FUNC_01&VEN_10EC&DEV_0236.zip`
- **`PresetZipEntry`**: `6/0/EFX/AnyOutput/AnyContent/Preset.bin`
- **`Preset.bin` SHA-256**: `aad0a9ff82ea1cf27b56caf0a0f8b40d2089472cc6b0b643acd99766d4fcab6f`
- **`Engine`**: `SEHDRA`
- **Components (`(comp_type, comp_id)`)**: `[(1, 0), (3, 1), (2, 2), (0, 3), (4, 4), (5, 5)]`
- **Registry Parity Check**: All parameter blobs in `Preset.bin` (`modules 0..5`) were diffed against live `HKLM\SOFTWARE\SoundResearch\APO\HDAUDIO\FUNC_01&VEN_10EC&DEV_0236\0\EFX\SEHDRA\AnyOutput\GlobalProfile\AnyContent\Parameters`; every active DSP parameter matched (only `WriteTime` / internal timestamps differed).

---

## 3. DSP Architecture & Reverse-Engineering Findings

### 3.1 `RtkAPOMFX` (Realtek 10-Band Graphic EQ)
Stored in `FxProperties` key `{4b361010-def7-43a1-a5dc-071d955b62f7},6` as a `VT_BLOB` containing 10 signed 32-bit integers in centi-dB (`value / 100.0`):

| ISO Band (Hz) | 31 | 62 | 125 | 250 | 500 | 1000 | 2000 | 4000 | 8000 | 16000 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Gain (dB)** | -3.6 | 0.0 | +4.2 | +5.3 | +5.9 | +5.3 | +2.5 | +2.0 | +1.0 | +0.5 |

*Note*: Because `RtkAPOMFX` is an optional user/OEM graphic EQ layer on top of `SEHDRA`, this repo provides both **SEHDRA-only** and **Combined (`RtkAPOMFX` + `SEHDRA`)** IRs so Dion can choose his preference on Linux.

### 3.2 `SEHDRA64.dll` Signal Processing Modules (`Preset.bin`)
`SEHDRA64.dll` implements Sound Research's 6-module DSP chain:
- **Module 4 (5-Band Multiband Compressor / DRC)**: Crossovers at `400 Hz`, `2000 Hz`, `4000 Hz`, `6000 Hz` (pids `10..14`) with per-band compression thresholds/ratios/make-up gains (`pids 15..19`). Keeps speaker excursion controlled and boosts perceived loudness at high input levels.
- **Module 5 (Speaker Compensation, FIR, HPF, PEQ, & Limiter)**:
  - **High-Pass Filter (`pid 19/20`)**: **ON**, `Fc = 231.82 Hz` (protects micro-speakers from sub-bass over-excursion; combined with FIR roll-off, response is `-20.70 dB` at 125 Hz and `-72.29 dB` at 31.5 Hz).
  - **17-Band Parametric EQ (`pid 17/18`) + 2 Active Extra PEQ Bands (`pid 21`, `pid 23`)** (`pid 25` at `1700 Hz` is disabled):

| Source | Band | Frequency (Hz) | Q | Gain (dB) | Role |
| :--- | :---: | ---: | ---: | ---: | :--- |
| `peq_bands_17` | 0 | 254.01 | 2.100 | +4.75 | Upper-bass warmth above HPF cutoff |
| `extra_peq (pid 21)` | — | 300.00 | 1.200 | -2.00 | Chassis resonance trim |
| `peq_bands_17` | 1 | 310.92 | 2.100 | +1.53 | Low-mid body |
| `peq_bands_17` | 2 | 479.51 | 2.100 | -1.06 | Lower-mid boxiness cut |
| `peq_bands_17` | 3 | 538.23 | 3.300 | -1.20 | Narrow boxiness cut |
| `peq_bands_17` | 4 | 761.17 | 2.300 | -3.31 | Midrange nasal notch |
| `peq_bands_17` | 5 | 783.47 | 2.100 | -3.19 | Midrange nasal notch |
| `extra_peq (pid 23)` | — | 840.00 | 2.000 | -5.00 | Strong 840 Hz enclosure resonance dip |
| `peq_bands_17` | 6 | 1208.28 | 2.100 | +2.25 | Vocal clarity boost |
| `peq_bands_17` | 7 | 1522.34 | 3.200 | +0.64 | Presence fill |
| `peq_bands_17` | 8 | 1612.86 | 2.100 | +0.65 | Presence fill |
| `peq_bands_17` | 9 | 2416.56 | 2.100 | +1.51 | Vocal intelligibility |
| `peq_bands_17` | 10 | 3044.67 | 2.100 | +0.50 | Upper-mid presence |
| `peq_bands_17` | 11 | 3417.53 | 2.500 | +1.18 | Upper-mid presence |
| `peq_bands_17` | 12 | 4183.24 | 2.100 | +2.14 | Crispness / detail |
| `peq_bands_17` | 13 | 5747.57 | 4.000 | -2.04 | Sibilance tame |
| `peq_bands_17` | 14 | 7672.09 | 2.100 | -0.10 | Treble trim |
| `peq_bands_17` | 15 | 8611.63 | 2.600 | -4.75 | Harshness / ringing cut |
| `peq_bands_17` | 16 | 11167.90 | 4.000 | -0.63 | High-treble smooth |

  - **Linear-Phase FIR + Target Curve (`pid 13/14`)**: Contains a 265-point response table (`-45.46` dB to `+5.40` dB) and causes a `256`-sample (`5.33 ms` at 48 kHz) group-delay peak in the impulse response, plus sharp anti-aliasing/speaker roll-off near `20 kHz` (`-53.85 dB`).
  - **Output Limiter**: `-1.0 dBFS` ceiling (`pid 35/60`).

### 3.3 Extraction Methodology & Verification Proofs
- **Why `SEHDRA64.dll` Was Invoked Directly**: `SEAPO64.dll` attempts to write `WriteTime` and parameter keys to `HKLM\SOFTWARE\SoundResearch\APO` during initialization. Under a non-elevated Windows shell (`Medium Mandatory Level`), that write fails with `ERROR_ACCESS_DENIED`, causing `SEAPO64.dll` to silently bypass processing. Calling `SEHDRA64.dll` (`SEDSPAPI_Initialize` -> `SEDSPAPI_SetIOFormat` -> `SEDSPAPI_CreateComponent` -> `SEDSPAPI_SetParameter` -> `SEDSPAPI_Process`) in-process avoids any registry writes and executes the exact DSP engine directly.
- **Linearity Proof (`-26.02 dBFS` vs `-40.00 dBFS`)**: Injecting a `0.05` (`-26.02 dBFS`) impulse after a 20-block silent warmup stays cleanly below the DRC/limiter thresholds. Comparing normalized IRs between `0.01` and `0.05` yielded:
  - **Max sample difference (`0.01` vs `0.05`)**: `2.742e-06`
  - **Peak sample value**: `1.985025` at sample index `256` (`5.33 ms`)
  - **Tail RMS after 4096 samples**: `2.384e-07` (IR energy is fully captured inside 4096 samples)
  - **Stereo L/R symmetry (`L == R`)**: `0.0` max diff (`L=0.01, R=0` crossfeed check showed R peak of `1.110e-2` vs L peak `1.987`, i.e., negligible `-45 dB` crosstalk).

---

## 4. Full 31-Band 1/3-Octave Frequency Response & Headroom Caveat

Data below is extracted directly from [`output/eq_curve_analysis.json`](../output/eq_curve_analysis.json) at `48000 Hz`:

| Freq (Hz) | SEHDRA Raw (dB) | SEHDRA Norm (dB) | RtkAPOMFX Raw (dB) | Combined Raw (dB) |
| ---: | ---: | ---: | ---: | ---: |
| 20.0 | -77.58 | -90.50 | -1.92 | -85.31 |
| 25.0 | -73.99 | -86.90 | -1.28 | -81.85 |
| 31.5 | -72.29 | -85.21 | -0.48 | -84.79 |
| 40.0 | -65.67 | -78.58 | +0.49 | -67.87 |
| 50.0 | -58.62 | -71.54 | +1.52 | -57.95 |
| 63.0 | -49.99 | -62.90 | +2.73 | -47.56 |
| 80.0 | -40.20 | -53.12 | +4.14 | -36.19 |
| 100.0 | -30.56 | -43.48 | +5.44 | -25.14 |
| 125.0 | -20.70 | -33.62 | +6.21 | -14.50 |
| 160.0 | -9.87 | -22.79 | +6.39 | -3.48 |
| 200.0 | -0.77 | -13.68 | +6.93 | +6.17 |
| 250.0 | +5.74 | -7.18 | +7.42 | +13.15 |
| 315.0 | +8.05 | -4.87 | +7.27 | +15.32 |
| 400.0 | +7.58 | -5.34 | +7.50 | +15.08 |
| 500.0 | +5.51 | -7.41 | +7.86 | +13.37 |
| 630.0 | +3.24 | -9.67 | +7.44 | +10.69 |
| 800.0 | -0.83 | -13.74 | +7.18 | +6.36 |
| 1000.0 | +4.87 | -8.05 | +7.24 | +12.11 |
| 1250.0 | +9.56 | -3.35 | +6.57 | +16.13 |
| 1600.0 | +10.77 | -2.15 | +5.58 | +16.35 |
| 2000.0 | +10.01 | -2.91 | +5.06 | +15.07 |
| 2500.0 | +11.84 | -1.08 | +4.42 | +16.26 |
| 3150.0 | +12.23 | -0.68 | +3.86 | +16.09 |
| 4000.0 | +12.09 | -0.82 | +3.61 | +15.71 |
| 5000.0 | +9.58 | -3.33 | +3.14 | +12.73 |
| 6300.0 | +9.60 | -3.32 | +2.57 | +12.17 |
| 8000.0 | +3.88 | -9.04 | +2.19 | +6.07 |
| 10000.0 | +6.75 | -6.17 | +1.76 | +8.51 |
| 12500.0 | +6.73 | -6.18 | +1.26 | +7.99 |
| 16000.0 | +8.62 | -4.29 | +0.83 | +9.45 |
| 20000.0 | -53.85 | -66.77 | +0.48 | -53.37 |

### Headroom & Perceived Loudness Caveat (Important for Linux!)
- **Why `*_norm.wav` is quieter**: `SEHDRA` boosts 3.15 kHz by `+12.23 dB`, and `Combined` peaks at `+16.35 dB` around 1.6 kHz. To guarantee zero digital clipping in PipeWire's linear `convolver`, the normalized WAVs are scaled so peak spectral gain is `-0.5 dB`:
  - `SEHDRA` normalization offset: **`-12.92 dB`** (`-12.9181 dB`)
  - `RtkAPOMFX` normalization offset: **`-8.36 dB`** (`-8.3584 dB`)
  - `Combined` normalization offset: **`-17.02 dB`** (`-17.0209 dB`)
- **How Windows keeps volume loud**: Windows runs SEHDRA's multiband compressor + `-1.0 dBFS` limiter *after* the EQ boost, making quiet sounds louder while catching peaks.
- **How to match Windows loudness on Linux**:
  - If maximum volume feels too quiet with the pure convolver (`*_norm.wav`), add a **Compressor** (or **Multiband Compressor**) + **Limiter (`Threshold: -1.0 dB`)** after the convolver in **EasyEffects**, or apply safe digital makeup gain (`+6 dB` to `+10 dB`) into a `-1.0 dB` limiter. Do **not** use `*_raw.wav` in PipeWire without an explicit `-13 dB` / `-17 dB` preamp or downstream limiter, or 0 dBFS audio will clip harshly.

---

## 5. Artifact Inventory & Selection Guide

All WAV files are `48000 Hz`, 2 channels, 32-bit IEEE float (`wFormatTag = 3`), `4096` frames (`32826` bytes), directly compatible with `libsndfile` / PipeWire `convolver` / EasyEffects.

| File | Purpose | Recommended For |
| :--- | :--- | :--- |
| [`output/hp_14dk0xxx_sehdra_speaker_48k_norm.wav`](../output/hp_14dk0xxx_sehdra_speaker_48k_norm.wav) | SEHDRA speaker DSP only, normalized to `-0.5 dB` peak (`-12.92 dB` offset) | **Default recommendation** (accurate HP/Sound Research speaker tuning without Realtek's mid-bass boost) |
| [`output/hp_14dk0xxx_combined_rtk_sehdra_48k_norm.wav`](../output/hp_14dk0xxx_combined_rtk_sehdra_48k_norm.wav) | Full Windows chain (`RtkAPOMFX` + `SEHDRA`), normalized to `-0.5 dB` peak (`-17.02 dB` offset) | **1:1 match with Windows 11 desktop sound** as audited on Dion's machine |
| [`output/hp_14dk0xxx_rtk_eq_48k_norm.wav`](../output/hp_14dk0xxx_rtk_eq_48k_norm.wav) | Realtek 10-band EQ only (`-8.36 dB` offset) | Reference / mixing |
| [`output/hp_14dk0xxx_sehdra_speaker_48k_raw.wav`](../output/hp_14dk0xxx_sehdra_speaker_48k_raw.wav) | Unattenuated unity-input SEHDRA IR | Only if applying your own `-12.92 dB` preamp or post-EQ limiter |
| [`output/hp_14dk0xxx_combined_rtk_sehdra_48k_raw.wav`](../output/hp_14dk0xxx_combined_rtk_sehdra_48k_raw.wav) | Unattenuated unity-input Combined IR | Only if applying your own `-17.02 dB` preamp or post-EQ limiter |
| [`output/hp_14dk0xxx_sehdra_peq.txt`](../output/hp_14dk0xxx_sehdra_peq.txt) | EqualizerAPO text (`Preamp: -12.92 dB`, `231.82 Hz` HPF + 19 PEQ bands) | Import into **EasyEffects -> Equalizer -> APO Preset** |
| [`output/eq_curve_analysis.json`](../output/eq_curve_analysis.json) | Machine-readable audit metadata, PEQ params, and 31-band DFT table | Programmatic plotting or verification |
| [`pipewire/99-hp-14dk0xxx-speaker-convolver.conf`](../pipewire/99-hp-14dk0xxx-speaker-convolver.conf) | PipeWire `libpipewire-module-filter-chain` virtual sink using `convolver` | Native PipeWire without EasyEffects |
| [`pipewire/99-hp-14dk0xxx-speaker-peq.conf`](../pipewire/99-hp-14dk0xxx-speaker-peq.conf) | PipeWire `libpipewire-module-filter-chain` pure-biquad PEQ (`mixer` preamp + `bq_highpass` + 19 `bq_peaking` per channel) | Ultra-low-CPU / battery-friendly native PipeWire |

---

## 6. Linux AI Deployment, Speaker-Only Isolation & Troubleshooting Playbook

### Step 1: Inspect the Live Linux Audio Stack
Run these read-only checks first when assisting Dion on Linux:
```bash
wpctl status
pw-cli list-objects Node | grep -E "node.name|node.description|media.class|api.alsa"
cat /proc/asound/card*/codec#* | grep -E "Codec:|Subsystem Id:|Vendor Id:"
```
Verify you see `Codec: Realtek ALC236` and `Subsystem Id: 0x103c85e0` (note the exact ALSA sink `node.name`, typically `alsa_output.pci-0000_03_00.6.analog-stereo` or similar on AMD Picasso/Raven platforms).

### Step 2: Enforce Speaker-Only Routing (Do Not Corrupt Headphones!)
On Linux, the ALC236 analog stereo sink typically switches ports between `analog-output-speaker` and `analog-output-headphones` on the same ALSA card. Choose the cleanest method for Dion's setup:

1. **Best UX (Automatic Jack-Switch Detection): EasyEffects**
   - Install `easyeffects` (and `lsp-plugins` for limiter/compressor if desired).
   - Create an Output preset `HP-14dk0xxx-Speaker`:
     - Add **Convolver** -> load `output/hp_14dk0xxx_sehdra_speaker_48k_norm.wav` (or `...combined_rtk_sehdra_48k_norm.wav`).
     - *(Optional loudness recovery)*: Add **Limiter** (`Threshold: -1.0 dB`) + **Multiband Compressor** or **Input Gain** (`+6` to `+10 dB`) after the Convolver.
   - Create a second empty Output preset `Headphones-Flat` (no effects).
   - In EasyEffects **PipeWire -> Presets -> Autoloading**, bind `HP-14dk0xxx-Speaker` to the `analog-output-speaker` port and `Headphones-Flat` to `analog-output-headphones`.

2. **Minimal / No-GUI (Native PipeWire `filter-chain`)**
   - Copy the normalized WAV into `~/.config/pipewire/ir/` and copy `pipewire/99-hp-14dk0xxx-speaker-convolver.conf` (or `...-peq.conf`) into `~/.config/pipewire/pipewire.conf.d/`.
   - Replace `/home/<USER>` with `$HOME`.
   - Uncomment `target.object = "<EXACT_ALC236_ANALOG_SINK_NODE_NAME>"` in `playback.props` so Bluetooth/HDMI sinks never chain behind it.
   - Restart user services:
     ```bash
     systemctl --user restart pipewire pipewire-pulse wireplumber
     ```
   - Select `HP 14-dk0xxx Speaker DSP (SEHDRA)` as the speaker sink when using internal speakers, and switch back to the raw sink (or headphones sink) when plugging in 3.5 mm headphones—or configure a WirePlumber Lua/SPA script to bypass on `analog-output-headphones` port events.

### Step 3: Post-Deployment Verification Checklist on Linux
- Run `wpctl status` and confirm the virtual sink (`effect_input.hp_14dk0xxx_speaker_dsp`) is loaded with no errors in `journalctl --user -u pipewire -n 50`.
- Play 48 kHz test audio and check `pw-top` to verify the filter-chain node is running at `48000` Hz with zero xruns (`ERR` column = 0) and minimal CPU load.
- Confirm `libsndfile` loaded the WAV without sample-rate or format errors (all exported WAVs are already `48000 Hz`, 32-bit float stereo).
- Verify that switching to Bluetooth or headphones does **not** carry the speaker HPF/EQ curve.
