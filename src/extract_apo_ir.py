"""Live Windows APO and Sound Research SEHDRA64 impulse response extractor.

Single-run tracer script that audits active APOs on the HP Laptop 14-dk0xxx
Speaker endpoint (Realtek ALC236, 103c:85e0), captures impulse responses at
48000 Hz stereo float32 from RtkAPOMFX and SEHDRA64.dll, verifies linearity,
and exports normalized/raw WAVs plus PipeWire-ready analysis JSON and PEQ text.
"""

from __future__ import annotations

import ctypes
import json
import math
import struct
import sys
import winreg
import zipfile
from ctypes import wintypes
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.dsp_io import (  # noqa: E402
    compute_dft_response_db,
    export_equalizer_apo_txt,
    normalize_ir_peak_spectrum,
    write_wav_float32,
)
from src.preset_parser import (  # noqa: E402
    extract_sehdra_eq_params,
    parse_preset_bin,
    read_realtek_fx_eq,
)

SPEAKER_GUID = "{a9189f18-4ad8-433a-9152-e3fc7825593b}"
SPEAKER_ENDPOINT_ID = f"{{0.0.0.00000000}}.{SPEAKER_GUID}"
SAMPLE_RATE = 48000
BLOCK_FRAMES = 480
NUM_BLOCKS = 12
IR_LENGTH = 4096
IMPULSE_AMP = 0.05  # -26 dBFS keeps SEHDRA multiband compressor/limiter strictly linear

SEHDRA_DLL_PATH = (
    r"C:\Windows\System32\DriverStore\FileRepository"
    r"\seapo64.inf_amd64_40ca8089df7723ca\SEHDRA64.dll"
)
SEAPODAT_REG_PATH = r"SOFTWARE\SoundResearch\APO\HDAUDIO\FUNC_01&VEN_10EC&DEV_0236\0\EFX"
DEFAULT_ZIP_PATH = r"C:\Windows\System32\SEAPODAT.HDAUDIO.FUNC_01&VEN_10EC&DEV_0236.zip"
DEFAULT_ZIP_ENTRY = "6/0/EFX/AnyOutput/AnyContent/Preset.bin"

EFFECT_NAMES = {
    "{6F64ADC3-8211-11E2-8C70-2C27D7F001FA}": "AUDIO_EFFECT_TYPE_EQUALIZER",
    "{6F64ADCC-8211-11E2-8C70-2C27D7F001FA}": "AUDIO_EFFECT_TYPE_SPEAKER_COMPENSATION",
    "{6F64ADCD-8211-11E2-8C70-2C27D7F001FA}": "AUDIO_EFFECT_TYPE_DYNAMIC_RANGE_COMPRESSION",
}

APO_DEFS = [
    ("RtkAPOSFX", "SFX", "{DA2C9ECE-7418-4906-B4FA-0A00B3EB88AA}"),
    ("RtkAPOMFX", "MFX", "{A296D363-EE83-4af9-9BE7-729C1296150A}"),
    ("SEAPOEFX", "EFX", "{8F3540DF-18B0-4943-B916-D4A79801587D}"),
    ("RtkAPOEFX", "EFX", "{A29EB043-6CE2-4ee2-B38C-F58719E0D88F}"),
]

ONE_THIRD_OCTAVE_FREQS = [
    20.0, 25.0, 31.5, 40.0, 50.0, 63.0, 80.0, 100.0, 125.0, 160.0,
    200.0, 250.0, 315.0, 400.0, 500.0, 630.0, 800.0, 1000.0, 1250.0, 1600.0,
    2000.0, 2500.0, 3150.0, 4000.0, 5000.0, 6300.0, 8000.0, 10000.0, 12500.0, 16000.0, 20000.0,
]

ole32 = ctypes.windll.ole32
propsys = ctypes.windll.propsys


class GUID(ctypes.Structure):
    """Windows COM GUID structure."""

    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class PROPERTYKEY(ctypes.Structure):
    """Windows PROPERTYKEY structure."""

    _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]


class PROPVARIANT(ctypes.Structure):
    """Minimal x64 PROPVARIANT representation for IPropertyStore."""

    _fields_ = [
        ("vt", wintypes.WORD),
        ("r1", wintypes.WORD),
        ("r2", wintypes.WORD),
        ("r3", wintypes.WORD),
        ("val1", ctypes.c_uint64),
        ("val2", ctypes.c_uint64),
    ]


class WAVEFORMATEX(ctypes.Structure):
    """Windows WAVEFORMATEX structure."""

    _pack_ = 1
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


class WAVEFORMATEXTENSIBLE(ctypes.Structure):
    """Windows WAVEFORMATEXTENSIBLE structure."""

    _pack_ = 1
    _fields_ = [
        ("Format", WAVEFORMATEX),
        ("wValidBitsPerSample", wintypes.WORD),
        ("dwChannelMask", wintypes.DWORD),
        ("SubFormat", GUID),
    ]


class UNCOMPRESSED_AUDIO_FORMAT(ctypes.Structure):
    """APO UNCOMPRESSED_AUDIO_FORMAT structure."""

    _fields_ = [
        ("guidFormatType", GUID),
        ("dwSamplesPerFrame", wintypes.DWORD),
        ("dwBytesPerSampleContainer", wintypes.DWORD),
        ("dwValidBitsPerSample", wintypes.DWORD),
        ("fFramesPerSecond", ctypes.c_float),
        ("dwChannelMask", wintypes.DWORD),
    ]


class APO_CONNECTION_DESCRIPTOR(ctypes.Structure):
    """APO connection descriptor for LockForProcess."""

    _fields_ = [
        ("Type", ctypes.c_int),
        ("pBuffer", ctypes.c_size_t),
        ("u32MaxFrameCount", ctypes.c_uint32),
        ("pFormat", ctypes.c_void_p),
        ("u32Signature", ctypes.c_uint32),
    ]


class APO_CONNECTION_PROPERTY(ctypes.Structure):
    """APO connection property for APOProcess."""

    _fields_ = [
        ("pBuffer", ctypes.c_size_t),
        ("u32ValidFrameCount", ctypes.c_uint32),
        ("u32BufferFlags", ctypes.c_int),
        ("u32Signature", ctypes.c_uint32),
    ]


class APOInitSystemEffects2(ctypes.Structure):
    """Windows APOInitSystemEffects2 initialization payload."""

    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("clsid", GUID),
        ("pAPOEndpointProperties", ctypes.c_void_p),
        ("pAPOSystemEffectsProperties", ctypes.c_void_p),
        ("pReserved", ctypes.c_void_p),
        ("pDeviceCollection", ctypes.c_void_p),
        ("nSoftwareIoDeviceInCollection", ctypes.c_uint),
        ("nSoftwareIoConnectorIndex", ctypes.c_uint),
        ("AudioProcessingMode", GUID),
        ("InitializeForDiscoveryOnly", wintypes.BOOL),
    ]


class SE_IO_FMT(ctypes.Structure):
    """SEHDRA64.dll SEDSPAPI_SetIOFormat descriptor."""

    _fields_ = [
        ("channels", ctypes.c_int),
        ("mask", ctypes.c_int),
        ("reserved", ctypes.c_int),
        ("samplerate", ctypes.c_int),
    ]


class SE_IN(ctypes.Structure):
    """SEHDRA64.dll SEDSPAPI_Process input descriptor."""

    _fields_ = [
        ("ppChannels", ctypes.c_void_p),
        ("field8", ctypes.c_uint64),
        ("field10", ctypes.c_uint32),
        ("field14", ctypes.c_uint32),
    ]


class SE_OUT_INFO(ctypes.Structure):
    """SEHDRA64.dll SEDSPAPI_Process output/format descriptor."""

    _fields_ = [
        ("ch", ctypes.c_int),
        ("mask", ctypes.c_int),
        ("frames", ctypes.c_int),
        ("extra", ctypes.c_uint32 * 8),
    ]


def _guid(text: str) -> GUID:
    out = GUID()
    hr = ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(out))
    if hr != 0:
        raise ValueError(f"Invalid GUID string {text}: hr=0x{hr & 0xFFFFFFFF:08x}")
    return out


def _guid_str(g: GUID) -> str:
    d4 = bytes(g.Data4)
    return (
        f"{{{g.Data1:08X}-{g.Data2:04X}-{g.Data3:04X}-"
        f"{d4[0]:02X}{d4[1]:02X}-{d4[2:].hex().upper()}}}"
    )


def _vtbl(ptr: ctypes.c_void_p | int) -> ctypes.POINTER(ctypes.c_void_p):
    return ctypes.cast(
        ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0],
        ctypes.POINTER(ctypes.c_void_p),
    )


class PyAudioMediaType:
    """Minimal COM implementation of IAudioMediaType for 32-bit IEEE float stereo."""

    def __init__(self, sample_rate: int = SAMPLE_RATE, channels: int = 2) -> None:
        subfmt = _guid("{00000003-0000-0010-8000-00AA00389B71}")
        self.wf = WAVEFORMATEXTENSIBLE()
        self.wf.Format.wFormatTag = 0xFFFE
        self.wf.Format.nChannels = channels
        self.wf.Format.nSamplesPerSec = sample_rate
        self.wf.Format.wBitsPerSample = 32
        self.wf.Format.nBlockAlign = channels * 4
        self.wf.Format.nAvgBytesPerSec = sample_rate * channels * 4
        self.wf.Format.cbSize = 22
        self.wf.wValidBitsPerSample = 32
        self.wf.dwChannelMask = 3
        self.wf.SubFormat = subfmt
        self.uaf = UNCOMPRESSED_AUDIO_FORMAT(subfmt, channels, 4, 32, float(sample_rate), 3)

        qi_t = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))
        add_t = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
        iscomp_t = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL))
        iseq_t = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD))
        getaf_t = ctypes.WINFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)
        getuaf_t = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(UNCOMPRESSED_AUDIO_FORMAT))

        self._cbs = [
            qi_t(lambda t, r, p: (p.__setitem__(0, t), 0)[1]),
            add_t(lambda t: 1),
            add_t(lambda t: 1),
            iscomp_t(lambda t, pf: (pf.__setitem__(0, 0), 0)[1]),
            iseq_t(lambda t, o, pf: (pf.__setitem__(0, 0), 0)[1]),
            getaf_t(lambda t: ctypes.addressof(self.wf)),
            getuaf_t(lambda t, pu: (ctypes.memmove(pu, ctypes.byref(self.uaf), ctypes.sizeof(self.uaf)), 0)[1]),
        ]
        self._vtbl = (ctypes.c_void_p * 7)(*[ctypes.cast(cb, ctypes.c_void_p).value for cb in self._cbs])
        self._obj = ctypes.c_void_p(ctypes.addressof(self._vtbl))
        self.ptr = ctypes.addressof(self._obj)


def _load_fx_property_store(endpoint_guid: str) -> tuple[ctypes.c_void_p, list[Any]]:
    """Load HKLM FxProperties into an in-memory IPropertyStore."""
    iid_ps = _guid("{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}")
    p_fx = ctypes.c_void_p()
    hr = propsys.PSCreateMemoryPropertyStore(ctypes.byref(iid_ps), ctypes.byref(p_fx))
    if hr != 0:
        raise RuntimeError(f"PSCreateMemoryPropertyStore failed: hr=0x{hr & 0xFFFFFFFF:08x}")

    set_val = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT)
    )(_vtbl(p_fx)[6])

    keepalive: list[Any] = []
    reg_path = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render\{endpoint_guid}\FxProperties"
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, reg_path) as key:
        _, num_vals, _ = winreg.QueryInfoKey(key)
        for i in range(num_vals):
            name, val, typ = winreg.EnumValue(key, i)
            if "," not in name:
                continue
            g_str, pid_str = name.rsplit(",", 1)
            pk = PROPERTYKEY(_guid(g_str), int(pid_str))
            pv = PROPVARIANT()
            if typ == winreg.REG_DWORD:
                pv.vt = 19
                pv.val1 = val & 0xFFFFFFFF
            elif typ == winreg.REG_SZ:
                buf = ctypes.create_unicode_buffer(val)
                keepalive.append(buf)
                pv.vt = 31
                pv.val1 = ctypes.addressof(buf)
            elif typ == winreg.REG_BINARY and len(val) >= 8:
                vt = struct.unpack_from("<H", val, 0)[0]
                if vt == 11 and len(val) >= 10:
                    pv.vt = 11
                    pv.val1 = struct.unpack_from("<H", val, 8)[0]
                elif vt == 65:
                    payload = val[8:]
                    buf = ctypes.create_string_buffer(payload, len(payload))
                    keepalive.append(buf)
                    pv.vt = 65
                    pv.val1 = len(payload)
                    pv.val2 = ctypes.addressof(buf)
                elif vt == 3:
                    pv.vt = 3
                    pv.val1 = struct.unpack_from("<I", val, 8)[0]
                else:
                    continue
            else:
                continue
            set_val(p_fx, ctypes.byref(pk), ctypes.byref(pv))

    # Populate PKEY_AudioEndpoint_GUID and Disable_SysFx=0
    for pid, vt, val in [(4, 31, endpoint_guid), (5, 19, 0)]:
        pk = PROPERTYKEY(_guid("{1DA5D803-D492-4EDD-8C23-E0C0FFEE7F0E}"), pid)
        pv = PROPVARIANT()
        pv.vt = vt
        if vt == 31:
            buf = ctypes.create_unicode_buffer(val)
            keepalive.append(buf)
            pv.val1 = ctypes.addressof(buf)
        else:
            pv.val1 = val
        set_val(p_fx, ctypes.byref(pk), ctypes.byref(pv))

    return p_fx, keepalive


def _create_com_apo_context() -> dict[str, Any]:
    """Acquire IMMDevice, endpoint IPropertyStore, device collection, and FxProperties."""
    clsid_enum = _guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
    iid_enum = _guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
    p_enum = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(
        ctypes.byref(clsid_enum), None, 1, ctypes.byref(iid_enum), ctypes.byref(p_enum)
    )
    if hr != 0:
        raise RuntimeError(f"MMDeviceEnumerator CoCreateInstance failed: hr=0x{hr & 0xFFFFFFFF:08x}")

    vt_e = _vtbl(p_enum)
    p_dev = ctypes.c_void_p()
    hr = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p)
    )(vt_e[5])(p_enum, SPEAKER_ENDPOINT_ID, ctypes.byref(p_dev))
    if hr != 0:
        raise RuntimeError(f"GetDevice({SPEAKER_ENDPOINT_ID}) failed: hr=0x{hr & 0xFFFFFFFF:08x}")

    p_ep_props = ctypes.c_void_p()
    hr = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)
    )(_vtbl(p_dev)[4])(p_dev, 0, ctypes.byref(p_ep_props))
    if hr != 0:
        raise RuntimeError(f"OpenPropertyStore failed: hr=0x{hr & 0xFFFFFFFF:08x}")

    p_coll = ctypes.c_void_p()
    hr = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.c_int, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)
    )(vt_e[3])(p_enum, 0, 1, ctypes.byref(p_coll))
    if hr != 0:
        raise RuntimeError(f"EnumAudioEndpoints failed: hr=0x{hr & 0xFFFFFFFF:08x}")

    p_fx_props, keepalive = _load_fx_property_store(SPEAKER_GUID)
    return {
        "p_enum": p_enum,
        "p_dev": p_dev,
        "p_ep_props": p_ep_props,
        "p_fx_props": p_fx_props,
        "p_coll": p_coll,
        "keepalive": keepalive,
    }


def audit_and_process_com_apo(
    ctx: dict[str, Any], name: str, stage: str, clsid_str: str, input_blocks: list[list[float]] | None = None
) -> dict[str, Any]:
    """Instantiate a COM APO, query GetEffectsList, and process stereo float blocks."""
    iid_apo = _guid("{FD7F2B29-24D0-4b5c-B177-592C39F9CA10}")
    iid_rt = _guid("{9E1D6A6D-DDBC-4e95-A4C7-AD64BA37846C}")
    iid_cfg = _guid("{0E5ED805-ABA6-49c3-8F9A-2B8C889C4FA8}")
    iid_fx2 = _guid("{BAFE99D2-7436-44CE-9E0E-4D89AFBFFF56}")
    mode_default = _guid("{C18E2F7E-933D-4965-B7D1-1EEF228D2AF3}")

    clsid = _guid(clsid_str)
    p_apo = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(
        ctypes.byref(clsid), None, 1, ctypes.byref(iid_apo), ctypes.byref(p_apo)
    )
    if hr != 0:
        raise RuntimeError(f"{name} CoCreateInstance failed: hr=0x{hr & 0xFFFFFFFF:08x}")

    vt_a = _vtbl(p_apo)
    init = APOInitSystemEffects2(
        ctypes.sizeof(APOInitSystemEffects2),
        clsid,
        ctx["p_ep_props"].value,
        ctx["p_fx_props"].value,
        None,
        ctx["p_coll"].value,
        0,
        0,
        mode_default,
        0,
    )
    hr_init = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p)(
        vt_a[6]
    )(p_apo, ctypes.sizeof(init), ctypes.byref(init))
    if hr_init != 0:
        raise RuntimeError(f"{name} Initialize failed: hr=0x{hr_init & 0xFFFFFFFF:08x}")

    qi = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)
    )(vt_a[0])

    # Query active effect GUIDs
    p_fx2 = ctypes.c_void_p()
    effects: list[dict[str, str]] = []
    if qi(p_apo, ctypes.byref(iid_fx2), ctypes.byref(p_fx2)) == 0 and p_fx2.value:
        p_guids = ctypes.POINTER(GUID)()
        cnt = ctypes.c_uint(0)
        hr_fx = ctypes.WINFUNCTYPE(
            ctypes.c_long,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.POINTER(GUID)),
            ctypes.POINTER(ctypes.c_uint),
            wintypes.HANDLE,
        )(_vtbl(p_fx2)[3])(p_fx2, ctypes.byref(p_guids), ctypes.byref(cnt), None)
        if hr_fx == 0 and cnt.value > 0:
            for idx in range(cnt.value):
                gs = _guid_str(p_guids[idx])
                effects.append({"guid": gs, "name": EFFECT_NAMES.get(gs, "UNKNOWN_EFFECT")})
            ole32.CoTaskMemFree(p_guids)

    p_cfg = ctypes.c_void_p()
    p_rt = ctypes.c_void_p()
    qi(p_apo, ctypes.byref(iid_cfg), ctypes.byref(p_cfg))
    qi(p_apo, ctypes.byref(iid_rt), ctypes.byref(p_rt))

    mt = PyAudioMediaType(SAMPLE_RATE, 2)
    in_buf = (ctypes.c_float * (BLOCK_FRAMES * 2))()
    out_buf = (ctypes.c_float * (BLOCK_FRAMES * 2))()
    in_d = APO_CONNECTION_DESCRIPTOR(0, ctypes.addressof(in_buf), BLOCK_FRAMES, mt.ptr, 0x41434453)
    out_d = APO_CONNECTION_DESCRIPTOR(0, ctypes.addressof(out_buf), BLOCK_FRAMES, mt.ptr, 0x41434453)
    pp_i = (ctypes.POINTER(APO_CONNECTION_DESCRIPTOR) * 1)(ctypes.pointer(in_d))
    pp_o = (ctypes.POINTER(APO_CONNECTION_DESCRIPTOR) * 1)(ctypes.pointer(out_d))

    hr_lock = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p
    )(_vtbl(p_cfg)[3])(p_cfg, 1, pp_i, 1, pp_o)
    if hr_lock != 0:
        raise RuntimeError(f"{name} LockForProcess failed: hr=0x{hr_lock & 0xFFFFFFFF:08x}")

    in_p = APO_CONNECTION_PROPERTY(ctypes.addressof(in_buf), BLOCK_FRAMES, 1, 0x41435053)
    out_p = APO_CONNECTION_PROPERTY(ctypes.addressof(out_buf), BLOCK_FRAMES, 1, 0x41435053)
    pp_ip = (ctypes.POINTER(APO_CONNECTION_PROPERTY) * 1)(ctypes.pointer(in_p))
    pp_op = (ctypes.POINTER(APO_CONNECTION_PROPERTY) * 1)(ctypes.pointer(out_p))
    proc_fn = ctypes.WINFUNCTYPE(
        None, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p
    )(_vtbl(p_rt)[3])

    out_l: list[float] = []
    out_r: list[float] = []
    max_passthrough_err = 0.0

    for blk in range(NUM_BLOCKS):
        ctypes.memset(in_buf, 0, ctypes.sizeof(in_buf))
        if input_blocks is None:
            if blk == 0:
                in_buf[0] = IMPULSE_AMP
                in_buf[1] = IMPULSE_AMP
        else:
            src = input_blocks[blk]
            for i in range(BLOCK_FRAMES * 2):
                in_buf[i] = src[i]

        proc_fn(p_rt, 1, pp_ip, 1, pp_op)
        for i in range(BLOCK_FRAMES):
            dl = out_buf[2 * i] - in_buf[2 * i]
            dr = out_buf[2 * i + 1] - in_buf[2 * i + 1]
            max_passthrough_err = max(max_passthrough_err, abs(dl), abs(dr))
            out_l.append(float(out_buf[2 * i]))
            out_r.append(float(out_buf[2 * i + 1]))

    # Unlock and release COM pointers cleanly
    ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(_vtbl(p_cfg)[4])(p_cfg)
    for ptr in (p_fx2, p_rt, p_cfg, p_apo):
        if ptr.value:
            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(_vtbl(ptr)[2])(ptr)

    return {
        "name": name,
        "stage": stage,
        "clsid": clsid_str,
        "effects": effects,
        "passthrough": max_passthrough_err < 1e-6,
        "max_diff_from_input": max_passthrough_err,
        "raw_out_l": out_l,
        "raw_out_r": out_r,
    }


def _resolve_active_preset_location() -> tuple[str, str]:
    """Read active SEAPODAT zip path and entry from registry with verified fallback."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, SEAPODAT_REG_PATH) as key:
            zp, _ = winreg.QueryValueEx(key, "PresetZipPath")
            ze, _ = winreg.QueryValueEx(key, "PresetZipEntry")
            if zp and ze:
                return str(zp), str(ze)
    except OSError:
        pass
    return DEFAULT_ZIP_PATH, DEFAULT_ZIP_ENTRY


def _load_sehdra_dll() -> ctypes.CDLL:
    """Load SEHDRA64.dll and configure exact x64 ctypes signatures."""
    sehdra = ctypes.WinDLL(SEHDRA_DLL_PATH)
    sehdra.SEDSPAPI_Initialize.argtypes = [
        ctypes.c_int,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_int,
    ]
    sehdra.SEDSPAPI_Initialize.restype = ctypes.c_void_p
    sehdra.SEDSPAPI_Free.argtypes = [ctypes.c_void_p]
    sehdra.SEDSPAPI_Free.restype = None
    sehdra.SEDSPAPI_SetIOFormat.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(SE_IO_FMT),
        ctypes.POINTER(SE_IO_FMT),
    ]
    sehdra.SEDSPAPI_SetIOFormat.restype = ctypes.c_int
    sehdra.SEDSPAPI_CreateComponent.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    sehdra.SEDSPAPI_CreateComponent.restype = ctypes.c_int
    sehdra.SEDSPAPI_SetParameter.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_int,
    ]
    sehdra.SEDSPAPI_SetParameter.restype = ctypes.c_int
    sehdra.SEDSPAPI_Process.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(SE_IN),
        ctypes.POINTER(SE_OUT_INFO),
        ctypes.POINTER(SE_OUT_INFO),
    ]
    sehdra.SEDSPAPI_Process.restype = ctypes.c_int
    return sehdra


def run_sehdra_dsp(
    sehdra: ctypes.CDLL,
    parsed_preset: dict[str, Any],
    input_l: list[float],
    input_r: list[float],
    num_blocks: int = NUM_BLOCKS,
) -> tuple[list[float], list[float]]:
    """Run stereo float32 samples through a fresh SEHDRA64.dll DSP instance."""
    ctx = sehdra.SEDSPAPI_Initialize(0, "HDAUDIO", "", None, None, 0)
    if not ctx:
        raise RuntimeError("SEDSPAPI_Initialize returned NULL context")

    try:
        fmt = SE_IO_FMT(2, 3, 0, SAMPLE_RATE)
        sehdra.SEDSPAPI_SetIOFormat(ctx, ctypes.byref(fmt), ctypes.byref(fmt))

        for ctype, cid in parsed_preset["components"]:
            sehdra.SEDSPAPI_CreateComponent(ctx, int(ctype), int(cid), SAMPLE_RATE, SAMPLE_RATE)

        for mod_id, params in parsed_preset["modules"].items():
            for pid, payload in params.items():
                if payload:
                    buf = ctypes.create_string_buffer(payload, len(payload))
                    sehdra.SEDSPAPI_SetParameter(ctx, int(mod_id), int(pid), 0, buf, len(payload))

        ch_bufs = [(ctypes.c_float * BLOCK_FRAMES)() for _ in range(8)]
        ch_ptrs = (ctypes.c_void_p * 8)(*[ctypes.addressof(b) for b in ch_bufs])
        p_in = SE_IN(ctypes.addressof(ch_ptrs), 0, 0, 0)
        p_out = SE_OUT_INFO(2, 3, BLOCK_FRAMES)
        p_info = SE_OUT_INFO(2, 3, BLOCK_FRAMES)

        # Warm up 20 silent blocks to stabilize internal filter/detector state
        for _ in range(20):
            for b in ch_bufs:
                ctypes.memset(b, 0, ctypes.sizeof(b))
            sehdra.SEDSPAPI_Process(ctx, ctypes.byref(p_in), ctypes.byref(p_out), ctypes.byref(p_info))

        out_l: list[float] = []
        out_r: list[float] = []
        total_in = len(input_l)
        for blk in range(num_blocks):
            for b in ch_bufs:
                ctypes.memset(b, 0, ctypes.sizeof(b))
            base = blk * BLOCK_FRAMES
            for i in range(BLOCK_FRAMES):
                idx = base + i
                if idx < total_in:
                    ch_bufs[0][i] = float(input_l[idx])
                    ch_bufs[1][i] = float(input_r[idx])

            sehdra.SEDSPAPI_Process(ctx, ctypes.byref(p_in), ctypes.byref(p_out), ctypes.byref(p_info))
            out_l.extend(float(ch_bufs[0][i]) for i in range(BLOCK_FRAMES))
            out_r.extend(float(ch_bufs[1][i]) for i in range(BLOCK_FRAMES))

        return out_l, out_r
    finally:
        sehdra.SEDSPAPI_Free(ctx)


def main() -> int:
    output_dir = ROOT / "output"
    output_dir.mkdir(parents=True, exist_ok=True)

    hr_com = ole32.CoInitializeEx(None, 0)
    if hr_com not in (0, 1):
        raise RuntimeError(f"CoInitializeEx failed: hr=0x{hr_com & 0xFFFFFFFF:08x}")

    try:
        com_ctx = _create_com_apo_context()
        apo_audit: list[dict[str, Any]] = []
        rtk_mfx_result: dict[str, Any] | None = None

        for name, stage, clsid in APO_DEFS:
            res = audit_and_process_com_apo(com_ctx, name, stage, clsid)
            apo_audit.append(
                {
                    "name": res["name"],
                    "stage": res["stage"],
                    "clsid": res["clsid"],
                    "effects": res["effects"],
                    "passthrough_in_com": res["passthrough"],
                }
            )
            if name == "RtkAPOMFX":
                rtk_mfx_result = res

        assert rtk_mfx_result is not None
        rtk_raw_l = [x / IMPULSE_AMP for x in rtk_mfx_result["raw_out_l"][:IR_LENGTH]]
        rtk_raw_r = [x / IMPULSE_AMP for x in rtk_mfx_result["raw_out_r"][:IR_LENGTH]]

        # Load & parse active SEHDRA Preset.bin
        zip_path, zip_entry = _resolve_active_preset_location()
        with zipfile.ZipFile(zip_path) as zf:
            preset_bytes = zf.read(zip_entry)
        parsed_preset = parse_preset_bin(preset_bytes)
        eq_params = extract_sehdra_eq_params(parsed_preset)
        realtek_eq = read_realtek_fx_eq(SPEAKER_GUID)

        # Run SEHDRA64.dll directly
        sehdra = _load_sehdra_dll()
        unit_in = [IMPULSE_AMP] + [0.0] * (BLOCK_FRAMES * NUM_BLOCKS - 1)
        se_out_l, se_out_r = run_sehdra_dsp(sehdra, parsed_preset, unit_in, unit_in)
        se_raw_l = [x / IMPULSE_AMP for x in se_out_l[:IR_LENGTH]]
        se_raw_r = [x / IMPULSE_AMP for x in se_out_r[:IR_LENGTH]]

        # Linearity verification at 0.01 (-40 dBFS) vs 0.05 (-26 dBFS)
        low_amp = 0.01
        low_in = [low_amp] + [0.0] * (BLOCK_FRAMES * NUM_BLOCKS - 1)
        low_l, _ = run_sehdra_dsp(sehdra, parsed_preset, low_in, low_in)
        low_norm = [x / low_amp for x in low_l[:IR_LENGTH]]
        lin_max_diff = max(abs(a - b) for a, b in zip(se_raw_l, low_norm))
        tail_samples = [x / IMPULSE_AMP for x in se_out_l[IR_LENGTH:]]
        tail_rms = math.sqrt(sum(x * x for x in tail_samples) / max(1, len(tail_samples)))

        if lin_max_diff > 1e-3:
            raise RuntimeError(f"SEHDRA64 linearity check failed: max_diff={lin_max_diff:.6e}")

        # Combined chain: feed RtkAPOMFX 0.05-scaled output directly into SEHDRA64.dll
        comb_out_l, comb_out_r = run_sehdra_dsp(
            sehdra,
            parsed_preset,
            rtk_mfx_result["raw_out_l"],
            rtk_mfx_result["raw_out_r"],
        )
        comb_raw_l = [x / IMPULSE_AMP for x in comb_out_l[:IR_LENGTH]]
        comb_raw_r = [x / IMPULSE_AMP for x in comb_out_r[:IR_LENGTH]]

        # Normalize for safe PipeWire convolver headroom (-0.5 dB peak spectrum)
        se_norm_l, se_norm_r, se_offset_db = normalize_ir_peak_spectrum(se_raw_l, se_raw_r, SAMPLE_RATE, -0.5)
        comb_norm_l, comb_norm_r, comb_offset_db = normalize_ir_peak_spectrum(comb_raw_l, comb_raw_r, SAMPLE_RATE, -0.5)
        rtk_norm_l, rtk_norm_r, rtk_offset_db = normalize_ir_peak_spectrum(rtk_raw_l, rtk_raw_r, SAMPLE_RATE, -0.5)

        # Write WAV outputs
        write_wav_float32(output_dir / "hp_14dk0xxx_sehdra_speaker_48k_norm.wav", se_norm_l, se_norm_r, SAMPLE_RATE)
        write_wav_float32(output_dir / "hp_14dk0xxx_sehdra_speaker_48k_raw.wav", se_raw_l, se_raw_r, SAMPLE_RATE)
        write_wav_float32(output_dir / "hp_14dk0xxx_combined_rtk_sehdra_48k_norm.wav", comb_norm_l, comb_norm_r, SAMPLE_RATE)
        write_wav_float32(output_dir / "hp_14dk0xxx_combined_rtk_sehdra_48k_raw.wav", comb_raw_l, comb_raw_r, SAMPLE_RATE)
        write_wav_float32(output_dir / "hp_14dk0xxx_rtk_eq_48k_norm.wav", rtk_norm_l, rtk_norm_r, SAMPLE_RATE)

        # Export EqualizerAPO / EasyEffects PEQ text
        export_equalizer_apo_txt(output_dir / "hp_14dk0xxx_sehdra_peq.txt", eq_params, se_offset_db)

        # Frequency-domain analysis at 1/3-octave bands
        se_db = compute_dft_response_db(se_raw_l, SAMPLE_RATE, ONE_THIRD_OCTAVE_FREQS)
        rtk_db = compute_dft_response_db(rtk_raw_l, SAMPLE_RATE, ONE_THIRD_OCTAVE_FREQS)
        comb_db = compute_dft_response_db(comb_raw_l, SAMPLE_RATE, ONE_THIRD_OCTAVE_FREQS)
        se_norm_db = compute_dft_response_db(se_norm_l, SAMPLE_RATE, ONE_THIRD_OCTAVE_FREQS)

        analysis = {
            "device": {
                "laptop_model": "HP Laptop 14-dk0xxx",
                "codec": "Realtek ALC236",
                "subsystem_id": "103c:85e0",
                "endpoint_name": "Speaker (Realtek(R) Audio)",
                "endpoint_guid": SPEAKER_GUID,
                "sample_rate_hz": SAMPLE_RATE,
                "ir_length_samples": IR_LENGTH,
            },
            "active_apo_chain": apo_audit,
            "preset_source": {
                "zip_path": zip_path,
                "zip_entry": zip_entry,
                "sha256": parsed_preset["sha256"],
                "engine": parsed_preset["engine"],
                "components": parsed_preset["components"],
            },
            "verification": {
                "impulse_amp_dbfs": round(20.0 * math.log10(IMPULSE_AMP), 2),
                "linearity_0p01_vs_0p05_max_diff": lin_max_diff,
                "sehdra_peak_sample_value": round(max(abs(x) for x in se_raw_l), 6),
                "sehdra_peak_sample_index": max(range(len(se_raw_l)), key=lambda i: abs(se_raw_l[i])),
                "tail_rms_after_4096": tail_rms,
                "stereo_lr_max_diff_sehdra": max(abs(a - b) for a, b in zip(se_raw_l, se_raw_r)),
            },
            "normalization_offsets_db": {
                "sehdra_norm_offset_db": se_offset_db,
                "combined_norm_offset_db": comb_offset_db,
                "rtk_eq_norm_offset_db": rtk_offset_db,
            },
            "realtek_10band_fx_eq": realtek_eq,
            "sehdra_module5_eq": {
                "hpf": eq_params["hpf"],
                "peq_bands_17": eq_params["peq_bands"],
                "extra_peq": eq_params["extra_peq"],
            },
            "frequency_response_1_3_octave": [
                {
                    "freq_hz": f,
                    "sehdra_raw_db": round(s, 2),
                    "sehdra_norm_db": round(sn, 2),
                    "rtk_eq_raw_db": round(r, 2),
                    "combined_raw_db": round(c, 2),
                }
                for f, s, sn, r, c in zip(
                    ONE_THIRD_OCTAVE_FREQS, se_db, se_norm_db, rtk_db, comb_db
                )
            ],
        }
        (output_dir / "eq_curve_analysis.json").write_text(
            json.dumps(analysis, indent=2), encoding="utf-8"
        )

        print(f"Extraction complete. Output dir: {output_dir}")
        print(f"  Linearity diff (0.01 vs 0.05): {lin_max_diff:.3e}")
        print(f"  Tail RMS (>4096 samples)     : {tail_rms:.3e}")
        print(
            f"  Normalization offsets (dB)   : SEHDRA={se_offset_db:+.2f}, "
            f"RtkEQ={rtk_offset_db:+.2f}, Combined={comb_offset_db:+.2f}"
        )
        return 0
    finally:
        ole32.CoUninitialize()


if __name__ == "__main__":
    raise SystemExit(main())
