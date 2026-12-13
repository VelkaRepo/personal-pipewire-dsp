"""Unit tests for Preset.bin parser, float32 WAV writer, and DFT spectrum utilities."""

import math
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.dsp_io import (  # noqa: E402
    compute_dft_response_db,
    export_equalizer_apo_txt,
    normalize_ir_peak_spectrum,
    write_wav_float32,
)
from src.preset_parser import extract_sehdra_eq_params, parse_preset_bin  # noqa: E402


def _build_synthetic_preset() -> bytes:
    """Construct a valid minimal Preset.bin payload matching the SEHDRA layout."""
    version = 0x00100006
    sha256 = b"\xAA" * 32
    engine = b"SEHDRA\x00\x00"

    # Module table: struct_sz=20, flags=0, count=2, pairs=(1, 0), (5, 5)
    mod_table = struct.pack("<3i2i2i", 20, 0, 2, 1, 0, 5, 5)

    # Index section: module -1, pids -2..-1
    idx_entries = [
        struct.pack("<I", 1) + b"\x01",
        struct.pack("<I", 1) + b"\x00",
    ]
    idx_sec = struct.pack("<iii", -1, -2, -1) + b"".join(idx_entries)

    # Data section: module 5, pids 17..19
    # 17: 2 PEQ bands -> u16(6) + 2 * 3 floats
    peq_blob = struct.pack("<Hfff fff", 6, 250.0, 2.1, 4.5, 1000.0, 2.0, -3.0)
    # 18: mirror
    # 19: HPF -> <Bf (enabled=1, freq=231.82)
    hpf_blob = struct.pack("<Bf", 1, 231.82)

    dat_sec = (
        struct.pack("<iii", 5, 17, 19)
        + struct.pack("<I", len(peq_blob))
        + peq_blob
        + struct.pack("<I", len(peq_blob))
        + peq_blob
        + struct.pack("<I", len(hpf_blob))
        + hpf_blob
    )

    off_eng = 0x48
    off_mod = off_eng + len(engine)
    off_idx = off_mod + len(mod_table)
    off_dat = off_idx + len(idx_sec)

    header = (
        struct.pack("<I", version)
        + sha256
        + struct.pack(
            "<9I",
            0,
            off_eng,
            len(engine),
            off_mod,
            len(mod_table),
            off_idx,
            len(idx_sec),
            off_dat,
            len(dat_sec),
        )
    )
    return header + engine + mod_table + idx_sec + dat_sec


class TestPresetParser(unittest.TestCase):
    """Test cases for binary Preset.bin parsing and parameter extraction."""

    def test_parse_valid_synthetic_preset(self) -> None:
        blob = _build_synthetic_preset()
        parsed = parse_preset_bin(blob)
        self.assertEqual(parsed["engine"], "SEHDRA")
        self.assertEqual(parsed["version"], 0x00100006)
        self.assertEqual(parsed["components"], [(1, 0), (5, 5)])
        self.assertIn(-1, parsed["modules"])
        self.assertEqual(parsed["modules"][-1][-2], b"\x01")
        self.assertIn(5, parsed["modules"])

        eq = extract_sehdra_eq_params(parsed)
        self.assertTrue(eq["hpf"]["enabled"])
        self.assertAlmostEqual(eq["hpf"]["freq_hz"], 231.82, places=2)
        self.assertEqual(len(eq["peq_bands"]), 2)
        self.assertAlmostEqual(eq["peq_bands"][0]["freq_hz"], 250.0, places=2)
        self.assertAlmostEqual(eq["peq_bands"][0]["gain_db"], 4.5, places=2)

    def test_parse_truncated_or_malformed_raises(self) -> None:
        with self.assertRaises(ValueError):
            parse_preset_bin(b"short")

        bad = bytearray(_build_synthetic_preset())
        # Corrupt off_dat beyond buffer end
        struct.pack_into("<I", bad, 0x24 + 7 * 4, 0xFFFFFF)
        with self.assertRaises(ValueError):
            parse_preset_bin(bytes(bad))


class TestDspIo(unittest.TestCase):
    """Test cases for float32 WAV encoding, DFT response, and normalization."""

    def test_write_wav_float32_header_and_roundtrip(self) -> None:
        left = [1.0, -0.5, 0.25, 0.0]
        right = [0.5, 0.25, -0.25, 0.125]
        with tempfile.TemporaryDirectory() as td:
            wav_path = Path(td) / "test.wav"
            write_wav_float32(wav_path, left, right, sample_rate=48000)
            raw = wav_path.read_bytes()

        self.assertEqual(raw[0:4], b"RIFF")
        self.assertEqual(raw[8:12], b"WAVE")
        self.assertEqual(raw[12:16], b"fmt ")
        fmt_size = struct.unpack_from("<I", raw, 16)[0]
        self.assertEqual(fmt_size, 18)
        w_format_tag, channels, sr, byte_rate, block_align, bps, cb_size = (
            struct.unpack_from("<HHIIHHH", raw, 20)
        )
        self.assertEqual(w_format_tag, 3)  # WAVE_FORMAT_IEEE_FLOAT
        self.assertEqual(channels, 2)
        self.assertEqual(sr, 48000)
        self.assertEqual(bps, 32)
        self.assertEqual(block_align, 8)
        self.assertEqual(byte_rate, 48000 * 8)
        self.assertEqual(cb_size, 0)

        fact_id, fact_sz, fact_frames = struct.unpack_from("<4sII", raw, 38)
        self.assertEqual(fact_id, b"fact")
        self.assertEqual(fact_sz, 4)
        self.assertEqual(fact_frames, 4)

        data_id, data_sz = struct.unpack_from("<4sI", raw, 50)
        self.assertEqual(data_id, b"data")
        self.assertEqual(data_sz, 4 * 2 * 4)
        samples = struct.unpack_from("<8f", raw, 58)
        self.assertAlmostEqual(samples[0], 1.0, places=6)
        self.assertAlmostEqual(samples[1], 0.5, places=6)
        self.assertAlmostEqual(samples[4], 0.25, places=6)
        self.assertAlmostEqual(samples[7], 0.125, places=6)

    def test_compute_dft_response_unit_and_scaled_impulse(self) -> None:
        freqs = [100.0, 1000.0, 10000.0]
        unit_ir = [1.0] + [0.0] * 127
        resp = compute_dft_response_db(unit_ir, 48000, freqs)
        for val in resp:
            self.assertAlmostEqual(val, 0.0, places=5)

        # Delayed by 10 samples and scaled by 2.0 (+6.0206 dB)
        scaled_ir = [0.0] * 10 + [2.0] + [0.0] * 117
        resp_scaled = compute_dft_response_db(scaled_ir, 48000, freqs)
        expected_db = 20.0 * math.log10(2.0)
        for val in resp_scaled:
            self.assertAlmostEqual(val, expected_db, places=4)

    def test_normalize_ir_peak_spectrum_caps_gain(self) -> None:
        # Impulse scaled by 4.0 (+12.04 dB)
        left = [0.0] * 8 + [4.0] + [0.0] * 120
        right = [0.0] * 8 + [2.0] + [0.0] * 120
        norm_l, norm_r, offset_db = normalize_ir_peak_spectrum(
            left, right, sample_rate=48000, target_peak_db=-0.5
        )
        self.assertAlmostEqual(offset_db, -0.5 - 20.0 * math.log10(4.0), places=2)
        freqs = [20.0, 100.0, 1000.0, 5000.0, 18000.0]
        resp_l = compute_dft_response_db(norm_l, 48000, freqs)
        resp_r = compute_dft_response_db(norm_r, 48000, freqs)
        self.assertLessEqual(max(resp_l), -0.45)
        self.assertLessEqual(max(resp_r), -0.45)
        self.assertAlmostEqual(max(resp_l), -0.5, places=2)

    def test_export_equalizer_apo_txt(self) -> None:
        eq = {
            "hpf": {"enabled": True, "freq_hz": 231.82},
            "peq_bands": [{"freq_hz": 254.0, "q": 2.1, "gain_db": 4.75}],
            "extra_peq": [{"enabled": True, "freq_hz": 300.0, "q": 1.2, "gain_db": -2.0}],
        }
        with tempfile.TemporaryDirectory() as td:
            out_txt = Path(td) / "peq.txt"
            export_equalizer_apo_txt(out_txt, eq, preamp_db=-12.23)
            text = out_txt.read_text(encoding="utf-8")
        self.assertIn("Preamp: -12.23 dB", text)
        self.assertIn("Filter: ON HP Fc 231.82 Hz", text)
        self.assertIn("Filter: ON PK Fc 254.00 Hz Gain 4.75 dB Q 2.100", text)
        self.assertIn("Filter: ON PK Fc 300.00 Hz Gain -2.00 dB Q 1.200", text)


if __name__ == "__main__":
    unittest.main()
