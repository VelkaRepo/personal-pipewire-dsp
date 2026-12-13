"""Binary Preset.bin parser and Windows FxProperties EQ reader."""

from __future__ import annotations

import struct
import winreg
from typing import Any

HEADER_SIZE = 0x48
REALTEK_EQ_PKEY = "{4b361010-def7-43a1-a5dc-071d955b62f7},6"
REALTEK_ISO_FREQS_HZ = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]


def _parse_module_blocks(data: bytes, start: int, length: int) -> dict[int, dict[int, bytes]]:
    """Parse sequential parameter blocks (mod_id, p_start, p_end, entries)."""
    end = start + length
    if start < 0 or length < 0 or end > len(data):
        raise ValueError(f"Section bounds [{start}:{end}] exceed buffer length {len(data)}")

    modules: dict[int, dict[int, bytes]] = {}
    pos = start
    while pos < end:
        if pos + 12 > end:
            raise ValueError(f"Truncated module header at offset 0x{pos:x}")
        mod_id, p_start, p_end = struct.unpack_from("<iii", data, pos)
        pos += 12

        params: dict[int, bytes] = {}
        if p_start <= p_end:
            for pid in range(p_start, p_end + 1):
                if pos + 4 > end:
                    raise ValueError(f"Truncated param length at offset 0x{pos:x} (mod={mod_id}, pid={pid})")
                sz = struct.unpack_from("<I", data, pos)[0]
                pos += 4
                if pos + sz > end:
                    raise ValueError(f"Truncated param payload at offset 0x{pos:x} (sz={sz})")
                if sz > 0:
                    params[pid] = data[pos : pos + sz]
                pos += sz
        modules[mod_id] = params
    return modules


def parse_preset_bin(data: bytes) -> dict[str, Any]:
    """Parse a Sound Research SEAPO Preset.bin blob into structured metadata and module parameters."""
    if not isinstance(data, (bytes, bytearray)) or len(data) < HEADER_SIZE:
        raise ValueError(f"Preset.bin too short: expected >= {HEADER_SIZE} bytes")

    try:
        version = struct.unpack_from("<I", data, 0x00)[0]
        sha256_bytes = bytes(data[0x04:0x24])
        flags, off_eng, len_eng, off_mod, len_mod, off_idx, len_idx, off_dat, len_dat = (
            struct.unpack_from("<9I", data, 0x24)
        )

        for name, off, ln in (
            ("engine", off_eng, len_eng),
            ("module_table", off_mod, len_mod),
            ("index_section", off_idx, len_idx),
            ("data_section", off_dat, len_dat),
        ):
            if off + ln > len(data):
                raise ValueError(f"Section '{name}' out of bounds: {off}+{ln} > {len(data)}")

        engine = data[off_eng : off_eng + len_eng].split(b"\x00", 1)[0].decode("ascii", errors="replace")

        components: list[tuple[int, int]] = []
        if len_mod >= 12:
            _, _, comp_count = struct.unpack_from("<3i", data, off_mod)
            expected_bytes = 12 + comp_count * 8
            if comp_count < 0 or expected_bytes > len_mod:
                raise ValueError(f"Invalid component count {comp_count} in module table")
            for idx in range(comp_count):
                ctype, cid = struct.unpack_from("<ii", data, off_mod + 12 + idx * 8)
                components.append((ctype, cid))

        modules: dict[int, dict[int, bytes]] = {}
        modules.update(_parse_module_blocks(data, off_idx, len_idx))
        modules.update(_parse_module_blocks(data, off_dat, len_dat))

        return {
            "version": version,
            "flags": flags,
            "sha256": sha256_bytes.hex(),
            "engine": engine,
            "components": components,
            "modules": modules,
        }
    except struct.error as exc:
        raise ValueError(f"Malformed Preset.bin binary structure: {exc}") from exc


def extract_sehdra_eq_params(parsed: dict[str, Any]) -> dict[str, Any]:
    """Decode EQ, HPF, and target-curve parameters from SEHDRA module 5."""
    modules = parsed.get("modules", {})
    mod5 = modules.get(5, {})
    if not mod5:
        raise ValueError("SEHDRA module 5 parameters not found in parsed Preset.bin")

    result: dict[str, Any] = {
        "hpf": {"enabled": False, "freq_hz": 0.0},
        "peq_bands": [],
        "extra_peq": [],
        "user_graphic_eq": [],
        "response_curve_265": [],
    }

    try:
        # 265-point frequency response / target curve (pid 13 / 14)
        blob13 = mod5.get(13) or mod5.get(14)
        if blob13 and len(blob13) >= 2:
            count = struct.unpack_from("<H", blob13, 0)[0]
            if 2 + count * 4 <= len(blob13):
                result["response_curve_265"] = [
                    round(val, 4) for val in struct.unpack_from(f"<{count}f", blob13, 2)
                ]

        # 17-band parametric EQ (pid 17 / 18): u16 count (= n_bands * 3) + <fff per band
        blob17 = mod5.get(17) or mod5.get(18)
        if blob17 and len(blob17) >= 2:
            fcount = struct.unpack_from("<H", blob17, 0)[0]
            n_bands = min(fcount // 3, (len(blob17) - 2) // 12)
            for idx in range(n_bands):
                freq, q_val, gain = struct.unpack_from("<fff", blob17, 2 + idx * 12)
                result["peq_bands"].append(
                    {
                        "freq_hz": round(freq, 4),
                        "q": round(q_val, 4),
                        "gain_db": round(gain, 4),
                    }
                )

        # High-pass filter (pid 19 / 20): <Bf (enabled, freq_hz)
        blob19 = mod5.get(19) or mod5.get(20)
        if blob19 and len(blob19) >= 5:
            en, freq = struct.unpack_from("<Bf", blob19, 0)
            result["hpf"] = {"enabled": bool(en), "freq_hz": round(freq, 4)}

        # Additional PEQ slots (pids 21, 23, 25; mirrored in 22, 24, 26)
        for pid in (21, 23, 25):
            blob = mod5.get(pid)
            if blob and len(blob) >= 13:
                en, freq, q_val, gain = struct.unpack_from("<Bfff", blob, 0)
                result["extra_peq"].append(
                    {
                        "pid": pid,
                        "enabled": bool(en),
                        "freq_hz": round(freq, 4),
                        "q": round(q_val, 4),
                        "gain_db": round(gain, 4),
                    }
                )

        # User 10-band graphic EQ (pids 117..126)
        for pid in range(117, 127):
            blob = mod5.get(pid)
            if blob and len(blob) >= 13:
                en, freq, q_val, gain = struct.unpack_from("<Bfff", blob, 0)
                result["user_graphic_eq"].append(
                    {
                        "enabled": bool(en),
                        "freq_hz": round(freq, 4),
                        "q": round(q_val, 4),
                        "gain_db": round(gain, 4),
                    }
                )
    except struct.error as exc:
        raise ValueError(f"Failed to decode SEHDRA module 5 EQ parameters: {exc}") from exc

    return result


def read_realtek_fx_eq(endpoint_guid: str) -> list[dict[str, float]]:
    """Read the 10-band Realtek APO graphic EQ (in dB) from Windows FxProperties."""
    guid_clean = endpoint_guid.strip()
    if not guid_clean.startswith("{"):
        guid_clean = f"{{{guid_clean}}}"
    reg_path = (
        rf"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render\{guid_clean}\FxProperties"
    )
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, reg_path) as key:
            raw_val, _ = winreg.QueryValueEx(key, REALTEK_EQ_PKEY)
    except OSError as exc:
        raise RuntimeError(f"Failed to read Realtek EQ from HKLM\\{reg_path}: {exc}") from exc

    if not isinstance(raw_val, (bytes, bytearray)) or len(raw_val) < 8 + 40:
        raise ValueError(f"Unexpected Realtek EQ blob length: {len(raw_val) if isinstance(raw_val, (bytes, bytearray)) else type(raw_val)}")

    # Skip 8-byte PROPVARIANT VT_BLOB header (vt=65, reserved, cbSize)
    gains_centidb = struct.unpack_from("<10i", raw_val, 8)
    return [
        {"freq_hz": float(freq), "gain_db": round(val / 100.0, 2)}
        for freq, val in zip(REALTEK_ISO_FREQS_HZ, gains_centidb)
    ]
