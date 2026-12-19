#!/usr/bin/env python3
"""Deterministic patcher, verifier, and inspector for Radxa Dragon Q8B qcadsp8280.mbn."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

STOCK_0244_SHA256 = "dee099c47bbf3e2b477200d541832cc251b532b8b55517a85de7154bf80cb2b8"
STOCK_0244_SIZE = 14668364
STOCK_PERIOD_NS = 40000
DEFAULT_PERIOD_NS = 27000

LPG_BITS_TABLE = (6, 9)
LPG_CLK_TABLE_HZ = (0, 1024, 32768, 19200000)
LPG_PREDIV_TABLE = (1, 3, 5, 6)

HASH_TABLE_FILE_OFF = 0x10A8
HASH_ENTRY_SIZE = 48
HASH_SEG_FILE_OFF = 0x1000
HASH_SEG_SIZE = 0x1DF0
SIG_FILE_OFF = 0x1588
SIG_SIZE = 0x68
CERT_FILE_OFF = 0x15F0
CERT_REGION_SIZE = 0x1800

PH15_INDEX = 15
PH15_ORIG_FILESZ = 0x1607A4
PH15_NEW_FILESZ = 0x160900
PH15_MEMSZ = 0x161000
PH15_FILE_OFF = 0x516000
PH15_VA_BASE = 0x60000000

QUIET_OFF = 0x6426B8
PERF_OFF = 0x6426DC
CFG_OFF = 0x642700
CPU_SENSORS_OFF = 0x642658
GPU_SENSORS_OFF = 0x642698

HOOK_CALLSITE_VA = 0x60041234
HOOK_CALLSITE_FILE_OFF = PH15_FILE_OFF + (HOOK_CALLSITE_VA - PH15_VA_BASE)
ORIG_CALL_WORD = 0x5A00C246
HOOK_CALL_WORD = 0x5A23FAE6

HOOK_VA = 0x60160800
HOOK_FILE_OFF = PH15_FILE_OFF + (HOOK_VA - PH15_VA_BASE)
HOOK_CFG_VA = 0x601608E0
HOOK_CFG_FILE_OFF = PH15_FILE_OFF + (HOOK_CFG_VA - PH15_VA_BASE)
HOOK_STATE_VA = 0x60237F00

HOOK_BYTES = bytes.fromhex(
    "03c09da0ff609ea7fee19ea7fde29ea7"
    "58c7dc5be3ff9e9744c0839134c04415"
    "2358010605c400785701560048408591"
    "fc4d020609c08049c17f9e97a2ff9e97"
    "1cc1c714004248f21ac8205c42480206"
    "8ac68049004a64f212c8005c29c009b0"
    "004966f20cc8205c00406470fc4d0206"
    "00c980481ec01e96fc4d020600c68048"
    "1ec01e9605c00078fc4d020600c58048"
    "1ec01e96"
)


def parse_elf_phdrs(buf: bytes | bytearray) -> tuple[int, int, int, list[tuple[int, ...]]]:
    if buf[:4] != b"\x7fELF" or buf[4] != 1 or buf[5] != 1:
        raise ValueError("Input is not a 32-bit little-endian ELF file")
    e_machine = struct.unpack_from("<H", buf, 18)[0]
    if e_machine != 164:
        raise ValueError(f"Expected Qualcomm Hexagon (e_machine=164), got {e_machine}")
    e_phoff = struct.unpack_from("<I", buf, 28)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", buf, 42)
    phdrs = [
        struct.unpack_from("<IIIIIIII", buf, e_phoff + idx * e_phentsize)
        for idx in range(e_phnum)
    ]
    return e_phoff, e_phentsize, e_phnum, phdrs


def verify_hashes(buf: bytes | bytearray) -> list[str]:
    errors: list[str] = []
    _, _, e_phnum, phdrs = parse_elf_phdrs(buf)
    for idx, phdr in enumerate(phdrs):
        _, p_offset, _, _, p_filesz, _, _, _ = phdr
        slot_off = HASH_TABLE_FILE_OFF + idx * HASH_ENTRY_SIZE
        slot = bytes(buf[slot_off : slot_off + HASH_ENTRY_SIZE])
        if idx == 1 or p_filesz == 0:
            if slot != b"\x00" * HASH_ENTRY_SIZE:
                errors.append(f"PH[{idx}] hash slot expected all zeros")
        else:
            digest = hashlib.sha384(buf[p_offset : p_offset + p_filesz]).digest()
            if slot != digest:
                errors.append(f"PH[{idx}] SHA-384 mismatch")
    return errors


def recompute_hashes(buf: bytearray) -> None:
    _, _, _, phdrs = parse_elf_phdrs(buf)
    for idx, phdr in enumerate(phdrs):
        _, p_offset, _, _, p_filesz, _, _, _ = phdr
        slot_off = HASH_TABLE_FILE_OFF + idx * HASH_ENTRY_SIZE
        if idx == 1 or p_filesz == 0:
            buf[slot_off : slot_off + HASH_ENTRY_SIZE] = b"\x00" * HASH_ENTRY_SIZE
        else:
            buf[slot_off : slot_off + HASH_ENTRY_SIZE] = hashlib.sha384(
                buf[p_offset : p_offset + p_filesz]
            ).digest()


def extract_text_from_elf32(elf_bytes: bytes) -> bytes:
    e_shoff = struct.unpack_from("<I", elf_bytes, 32)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", elf_bytes, 46)
    shstr_off = struct.unpack_from("<I", elf_bytes, e_shoff + e_shstrndx * e_shentsize + 16)[0]
    for idx in range(e_shnum):
        sh_off = e_shoff + idx * e_shentsize
        sh_name, _, _, _, sec_off, sec_size = struct.unpack_from("<6I", elf_bytes, sh_off)
        name_end = elf_bytes.index(b"\x00", shstr_off + sh_name)
        if elf_bytes[shstr_off + sh_name : name_end] == b".text":
            return elf_bytes[sec_off : sec_off + sec_size]
    raise ValueError("No .text section found in assembled object")


def assemble_hook_with_llvm(asm_path: Path, llvm_mc: str) -> tuple[bytes, bytes]:
    with tempfile.TemporaryDirectory() as td:
        hook_obj = Path(td) / "hook.o"
        proc = subprocess.run(
            [llvm_mc, "-triple=hexagon", "-mcpu=hexagonv68", "-filetype=obj", str(asm_path), "-o", str(hook_obj)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"llvm-mc failed:\n{proc.stderr}")
        hook_bytes = extract_text_from_elf32(hook_obj.read_bytes())

        call_src = Path(td) / "call.s"
        call_obj = Path(td) / "call.o"
        rel = HOOK_VA - HOOK_CALLSITE_VA
        call_src.write_text(f"    .text\n    {{ call #{hex(rel)} }}\n", encoding="utf-8")
        proc2 = subprocess.run(
            [llvm_mc, "-triple=hexagon", "-mcpu=hexagonv68", "-filetype=obj", str(call_src), "-o", str(call_obj)],
            capture_output=True,
            text=True,
        )
        if proc2.returncode != 0:
            raise RuntimeError(f"llvm-mc callsite failed:\n{proc2.stderr}")
        call_bytes = extract_text_from_elf32(call_obj.read_bytes())
        return hook_bytes, call_bytes


def apply_self_sign(buf: bytearray) -> None:
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        ext_cfg = td_path / "ext.cnf"
        ext_cfg.write_text(
            "[ root_ext ]\n"
            "subjectKeyIdentifier = hash\n"
            "basicConstraints = CA:TRUE\n"
            "keyUsage = keyCertSign, cRLSign\n\n"
            "[ sub_ext ]\n"
            "authorityKeyIdentifier = keyid\n"
            "subjectKeyIdentifier = hash\n"
            "basicConstraints = CA:TRUE, pathlen:0\n"
            "keyUsage = keyCertSign\n\n"
            "[ leaf_ext ]\n"
            "authorityKeyIdentifier = keyid\n"
            "basicConstraints = CA:FALSE, pathlen:0\n"
            "keyUsage = digitalSignature\n"
            "extendedKeyUsage = codeSigning\n"
            "subjectKeyIdentifier = hash\n",
            encoding="utf-8",
        )

        def run(cmd: list[str]) -> None:
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode != 0:
                raise RuntimeError(f"openssl failed: {cmd}\n{res.stderr}")

        for name in ("root", "sub", "leaf"):
            run(["openssl", "ecparam", "-name", "secp384r1", "-genkey", "-noout", "-out", str(td_path / f"{name}.key")])

        run([
            "openssl", "req", "-new", "-key", str(td_path / "root.key"), "-sha384",
            "-subj", "/C=US/CN=Q8B Community Test Root CA/O=Community/ST=NA",
            "-out", str(td_path / "root.csr"),
        ])
        run([
            "openssl", "x509", "-req", "-in", str(td_path / "root.csr"),
            "-signkey", str(td_path / "root.key"), "-days", "7300", "-sha384",
            "-set_serial", "1", "-extfile", str(ext_cfg), "-extensions", "root_ext",
            "-out", str(td_path / "root.pem"),
        ])
        run([
            "openssl", "req", "-new", "-key", str(td_path / "sub.key"), "-sha384",
            "-subj", "/C=US/CN=Q8B Community Attestation CA/O=Community/ST=NA",
            "-out", str(td_path / "sub.csr"),
        ])
        run([
            "openssl", "x509", "-req", "-in", str(td_path / "sub.csr"),
            "-CA", str(td_path / "root.pem"), "-CAkey", str(td_path / "root.key"),
            "-days", "7300", "-sha384", "-set_serial", "1",
            "-extfile", str(ext_cfg), "-extensions", "sub_ext",
            "-out", str(td_path / "sub.pem"),
        ])
        run([
            "openssl", "req", "-new", "-key", str(td_path / "leaf.key"), "-sha384",
            "-subj", "/C=US/CN=Q8B Community Test User/O=Community/ST=NA",
            "-out", str(td_path / "leaf.csr"),
        ])
        run([
            "openssl", "x509", "-req", "-in", str(td_path / "leaf.csr"),
            "-CA", str(td_path / "sub.pem"), "-CAkey", str(td_path / "sub.key"),
            "-days", "7300", "-sha384", "-set_serial", "1",
            "-extfile", str(ext_cfg), "-extensions", "leaf_ext",
            "-out", str(td_path / "leaf.pem"),
        ])

        chain = b""
        for name in ("leaf", "sub", "root"):
            der_path = td_path / f"{name}.der"
            run(["openssl", "x509", "-in", str(td_path / f"{name}.pem"), "-outform", "DER", "-out", str(der_path)])
            chain += der_path.read_bytes()
        if len(chain) > CERT_REGION_SIZE:
            raise RuntimeError(f"Generated certificate chain too large: {len(chain)} bytes")
        chain_padded = chain + b"\xff" * (CERT_REGION_SIZE - len(chain))

        msg_path = td_path / "msg.bin"
        sig_path = td_path / "sig.der"
        msg_path.write_bytes(bytes(buf[HASH_SEG_FILE_OFF:SIG_FILE_OFF]))
        sig = b""
        for _ in range(64):
            run(["openssl", "dgst", "-sha384", "-sign", str(td_path / "leaf.key"), "-out", str(sig_path), str(msg_path)])
            sig = sig_path.read_bytes()
            if len(sig) == SIG_SIZE:
                break
        if len(sig) != SIG_SIZE:
            raise RuntimeError(f"Failed to generate exact {SIG_SIZE}-byte ECDSA-P384 signature")
        buf[SIG_FILE_OFF : SIG_FILE_OFF + SIG_SIZE] = sig
        buf[CERT_FILE_OFF : CERT_FILE_OFF + CERT_REGION_SIZE] = chain_padded


def read_profile(buf: bytes | bytearray, off: int) -> dict[str, int]:
    vals = struct.unpack_from("<9I", buf, off)
    return {
        "id": vals[0],
        "name_ptr": vals[1],
        "base_duty_ns": vals[2],
        "cpu_start_deci_c": vals[3],
        "cpu_full_deci_c": vals[4],
        "gpu_start_deci_c": vals[5],
        "gpu_full_deci_c": vals[6],
        "ramp_up_ns": vals[7],
        "ramp_down_ns": vals[8],
    }


def predict_lpg_mode(period_ns: int) -> dict[str, int | float]:
    best: dict[str, int | float] | None = None
    best_err: int | None = None
    nsec_per_sec = 1_000_000_000
    for bits in LPG_BITS_TABLE:
        max_val = (1 << bits) - 1
        for clk_sel in range(1, len(LPG_CLK_TABLE_HZ)):
            clk_hz = LPG_CLK_TABLE_HZ[clk_sel]
            for prediv in LPG_PREDIV_TABLE:
                base_num = prediv * max_val * nsec_per_sec
                if base_num > period_ns * clk_hz:
                    continue
                ratio = (period_ns * clk_hz) // base_num
                exp = min(7, ratio.bit_length() - 1)
                actual = (base_num * (1 << exp)) // clk_hz
                if actual > period_ns:
                    continue
                err = period_ns - actual
                if best is None or best_err is None or err < best_err:
                    best_err = err
                    best = {
                        "actual_period_ns": actual,
                        "freq_khz": round(1_000_000 / actual, 2),
                        "bits": bits,
                        "max_val": max_val,
                        "clk_hz": clk_hz,
                        "prediv": prediv,
                        "exp": exp,
                        "glitch_ns": round(actual / (1 << bits), 1),
                        "glitch_pct": round(100.0 / (1 << bits), 3),
                    }
    if best is None:
        raise ValueError(f"No valid LPG configuration for period_ns={period_ns}")
    return best


def write_profile(buf: bytearray, off: int, prof: dict[str, int]) -> None:
    struct.pack_into(
        "<9I",
        buf,
        off,
        prof["id"],
        prof["name_ptr"],
        prof["base_duty_ns"],
        prof["cpu_start_deci_c"],
        prof["cpu_full_deci_c"],
        prof["gpu_start_deci_c"],
        prof["gpu_full_deci_c"],
        prof["ramp_up_ns"],
        prof["ramp_down_ns"],
    )


def inspect_firmware(buf: bytes | bytearray) -> dict:
    e_phoff, e_phentsize, e_phnum, phdrs = parse_elf_phdrs(buf)
    cfg = struct.unpack_from("<11I", buf, CFG_OFF)
    quiet = read_profile(buf, QUIET_OFF)
    perf = read_profile(buf, PERF_OFF)
    ph15 = phdrs[PH15_INDEX]
    call_word = struct.unpack_from("<I", buf, HOOK_CALLSITE_FILE_OFF)[0]
    hook_installed = call_word == HOOK_CALL_WORD and ph15[4] >= PH15_NEW_FILESZ
    debounce = None
    if hook_installed:
        ticks, bypass_cpu, bypass_gpu = struct.unpack_from("<3I", buf, HOOK_CFG_FILE_OFF)
        debounce = {
            "enabled": True,
            "hook_va": hex(HOOK_VA),
            "state_va": hex(HOOK_STATE_VA),
            "debounce_ticks": ticks,
            "debounce_seconds": round(ticks * cfg[2] / 1_000_000, 3),
            "bypass_cpu_c": bypass_cpu / 10.0,
            "bypass_gpu_c": bypass_gpu / 10.0,
        }
    return {
        "sha256": hashlib.sha256(buf).hexdigest(),
        "size": len(buf),
        "ph_count": e_phnum,
        "ph15_filesz": hex(ph15[4]),
        "ph15_memsz": hex(ph15[5]),
        "pwm_channel": cfg[0],
        "period_ns": cfg[1],
        "lpg_mode": predict_lpg_mode(cfg[1]),
        "poll_interval_us": cfg[2],
        "fault_threshold": cfg[3],
        "default_profile": "quiet" if cfg[4] == 0 else "performance",
        "quiet": {
            "base_duty_ns": quiet["base_duty_ns"],
            "min_fan_pct": round((cfg[1] - quiet["base_duty_ns"]) * 100 / cfg[1], 1),
            "cpu_range_c": [quiet["cpu_start_deci_c"] / 10.0, quiet["cpu_full_deci_c"] / 10.0],
            "gpu_range_c": [quiet["gpu_start_deci_c"] / 10.0, quiet["gpu_full_deci_c"] / 10.0],
            "ramp_up_ns": quiet["ramp_up_ns"],
            "ramp_down_ns": quiet["ramp_down_ns"],
        },
        "performance": {
            "base_duty_ns": perf["base_duty_ns"],
            "min_fan_pct": round((cfg[1] - perf["base_duty_ns"]) * 100 / cfg[1], 1),
            "cpu_range_c": [perf["cpu_start_deci_c"] / 10.0, perf["cpu_full_deci_c"] / 10.0],
            "gpu_range_c": [perf["gpu_start_deci_c"] / 10.0, perf["gpu_full_deci_c"] / 10.0],
            "ramp_up_ns": perf["ramp_up_ns"],
            "ramp_down_ns": perf["ramp_down_ns"],
        },
        "debounce": debounce or {"enabled": False},
        "hash_errors": verify_hashes(buf),
    }


def validate_range(value: int, low: int, high: int, label: str) -> None:
    if not (low <= value <= high):
        raise ValueError(f"{label}={value} out of allowed range [{low}, {high}]")


def cmd_inspect(args: argparse.Namespace) -> int:
    data = Path(args.input).read_bytes()
    info = inspect_firmware(data)
    print(json.dumps(info, indent=2))
    return 1 if info["hash_errors"] else 0


def cmd_verify(args: argparse.Namespace) -> int:
    data = Path(args.input).read_bytes()
    info = inspect_firmware(data)
    if info["hash_errors"]:
        print("FAIL:", "; ".join(info["hash_errors"]), file=sys.stderr)
        return 1
    lpg = info["lpg_mode"]
    print(f"OK: {info['sha256']} ({info['size']} bytes, all {info['ph_count']} PH SHA-384 hashes valid)")
    print(
        f"PWM: period={info['period_ns']}ns (actual {lpg['actual_period_ns']}ns, "
        f"{lpg['freq_khz']}kHz, {lpg['bits']}-bit, glitch {lpg['glitch_ns']}ns/{lpg['glitch_pct']}%)"
    )
    if info["debounce"]["enabled"]:
        deb = info["debounce"]
        print(
            f"Debounce: {deb['debounce_ticks']} ticks ({deb['debounce_seconds']}s), "
            f"bypass CPU>={deb['bypass_cpu_c']}C GPU>={deb['bypass_gpu_c']}C"
        )
    else:
        print("Debounce: disabled")
    return 0


def cmd_patch(args: argparse.Namespace) -> int:
    src_path = Path(args.input)
    out_path = Path(args.output)
    orig = src_path.read_bytes()
    orig_sha = hashlib.sha256(orig).hexdigest()
    if orig_sha != STOCK_0244_SHA256 and not args.allow_unknown:
        raise ValueError(
            f"Unexpected input SHA-256: {orig_sha}\n"
            f"Expected stock radxa-firmware-sc8280xp 0.2.44: {STOCK_0244_SHA256}\n"
            "Pass --allow-unknown only if you have verified offsets for your image."
        )
    if len(orig) != STOCK_0244_SIZE and not args.allow_unknown:
        raise ValueError(f"Unexpected input size: {len(orig)} (expected {STOCK_0244_SIZE})")

    buf = bytearray(orig)
    e_phoff, e_phentsize, _, phdrs = parse_elf_phdrs(buf)
    if phdrs[PH15_INDEX][1] != PH15_FILE_OFF or phdrs[PH15_INDEX][5] != PH15_MEMSZ:
        raise ValueError("PH[15] layout does not match expected Dragon Q8B ADSP image")
    if struct.unpack_from("<I", buf, CFG_OFF + 4)[0] != 40000:
        raise ValueError("Unexpected PWM period_ns at 0x642704 (expected 40000)")
    orig_call = struct.unpack_from("<I", buf, HOOK_CALLSITE_FILE_OFF)[0]
    if orig_call != ORIG_CALL_WORD and not args.allow_unknown:
        raise ValueError(f"Unexpected instruction at hook callsite 0x{HOOK_CALLSITE_VA:x}: 0x{orig_call:08x}")

    quiet = read_profile(buf, QUIET_OFF)
    perf = read_profile(buf, PERF_OFF)
    orig_period_ns = struct.unpack_from("<I", buf, CFG_OFF + 4)[0]
    period_ns = args.period_ns
    validate_range(period_ns, 3282, 1_000_000, "period_ns")
    struct.pack_into("<I", buf, CFG_OFF + 4, period_ns)
    if period_ns != orig_period_ns:
        for prof in (quiet, perf):
            prof["ramp_up_ns"] = max(1, int(round(prof["ramp_up_ns"] * period_ns / orig_period_ns)))
            prof["ramp_down_ns"] = max(1, int(round(prof["ramp_down_ns"] * period_ns / orig_period_ns)))

    quiet_base = period_ns if args.quiet_base_duty_ns is None else args.quiet_base_duty_ns
    perf_base = period_ns if args.perf_base_duty_ns is None else args.perf_base_duty_ns
    validate_range(quiet_base, 0, period_ns, "quiet_base_duty_ns")
    validate_range(perf_base, 0, period_ns, "perf_base_duty_ns")
    quiet["base_duty_ns"] = quiet_base
    perf["base_duty_ns"] = perf_base

    if args.perf_cpu_start is not None:
        perf["cpu_start_deci_c"] = int(round(args.perf_cpu_start * 10))
    if args.perf_cpu_full is not None:
        perf["cpu_full_deci_c"] = int(round(args.perf_cpu_full * 10))
    if args.perf_gpu_start is not None:
        perf["gpu_start_deci_c"] = int(round(args.perf_gpu_start * 10))
    if args.perf_gpu_full is not None:
        perf["gpu_full_deci_c"] = int(round(args.perf_gpu_full * 10))
    if args.quiet_cpu_start is not None:
        quiet["cpu_start_deci_c"] = int(round(args.quiet_cpu_start * 10))
    if args.quiet_cpu_full is not None:
        quiet["cpu_full_deci_c"] = int(round(args.quiet_cpu_full * 10))
    if args.quiet_gpu_start is not None:
        quiet["gpu_start_deci_c"] = int(round(args.quiet_gpu_start * 10))
    if args.quiet_gpu_full is not None:
        quiet["gpu_full_deci_c"] = int(round(args.quiet_gpu_full * 10))
    if args.perf_ramp_up is not None:
        perf["ramp_up_ns"] = args.perf_ramp_up
    if args.perf_ramp_down is not None:
        perf["ramp_down_ns"] = args.perf_ramp_down
    if args.quiet_ramp_up is not None:
        quiet["ramp_up_ns"] = args.quiet_ramp_up
    if args.quiet_ramp_down is not None:
        quiet["ramp_down_ns"] = args.quiet_ramp_down

    for label, prof in (("quiet", quiet), ("performance", perf)):
        if prof["cpu_full_deci_c"] <= prof["cpu_start_deci_c"]:
            raise ValueError(f"{label} cpu_full must be greater than cpu_start")
        if prof["gpu_full_deci_c"] <= prof["gpu_start_deci_c"]:
            raise ValueError(f"{label} gpu_full must be greater than gpu_start")
        validate_range(prof["ramp_up_ns"], 1, period_ns, f"{label}.ramp_up_ns")
        validate_range(prof["ramp_down_ns"], 1, period_ns, f"{label}.ramp_down_ns")

    write_profile(buf, QUIET_OFF, quiet)
    write_profile(buf, PERF_OFF, perf)

    if args.default_profile is not None:
        def_id = 0 if args.default_profile == "quiet" else 1
        struct.pack_into("<I", buf, CFG_OFF + 16, def_id)

    if not args.no_debounce:
        if args.assemble:
            asm_path = Path(__file__).resolve().parent.parent / "asm" / "debounce_hook.s"
            hook_bytes, call_bytes = assemble_hook_with_llvm(asm_path, args.llvm_mc)
            if hook_bytes != HOOK_BYTES:
                raise RuntimeError("Assembled hook bytes differ from embedded verified bytes")
            if struct.unpack_from("<I", call_bytes, 0)[0] != HOOK_CALL_WORD:
                raise RuntimeError("Assembled callsite word differs from embedded verified word")
        else:
            hook_bytes = HOOK_BYTES
            call_bytes = struct.pack("<I", HOOK_CALL_WORD)

        cave_end = PH15_FILE_OFF + PH15_NEW_FILESZ
        if HOOK_FILE_OFF + len(hook_bytes) > HOOK_CFG_FILE_OFF:
            raise ValueError("Debounce hook overlaps parameter block")
        if HOOK_CFG_FILE_OFF + 12 > cave_end:
            raise ValueError("Parameter block exceeds PH[15] expanded filesz")
        if any(buf[PH15_FILE_OFF + PH15_ORIG_FILESZ : cave_end]):
            raise ValueError("PH[15] tail code cave is not all zeros in input image")

        poll_us = struct.unpack_from("<I", buf, CFG_OFF + 8)[0]
        debounce_ticks = int(round(args.debounce_sec * 1_000_000 / poll_us))
        bypass_cpu = int(round(args.bypass_cpu_c * 10))
        bypass_gpu = int(round(args.bypass_gpu_c * 10))
        validate_range(debounce_ticks, 0, 600, "debounce_ticks")
        validate_range(bypass_cpu, 400, 950, "bypass_cpu_deci_c")
        validate_range(bypass_gpu, 350, 950, "bypass_gpu_deci_c")

        struct.pack_into("<I", buf, e_phoff + PH15_INDEX * e_phentsize + 16, PH15_NEW_FILESZ)
        buf[HOOK_FILE_OFF : HOOK_FILE_OFF + len(hook_bytes)] = hook_bytes
        struct.pack_into("<3I", buf, HOOK_CFG_FILE_OFF, debounce_ticks, bypass_cpu, bypass_gpu)
        buf[HOOK_CALLSITE_FILE_OFF : HOOK_CALLSITE_FILE_OFF + 4] = call_bytes

    recompute_hashes(buf)
    if args.self_sign:
        apply_self_sign(buf)

    errors = verify_hashes(buf)
    if errors:
        raise RuntimeError(f"Post-patch verification failed: {errors}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(buf)
    info = inspect_firmware(buf)
    print(f"Wrote {out_path} ({len(buf)} bytes)")
    print(f"SHA-256: {info['sha256']}")
    lpg = info["lpg_mode"]
    print(
        f"PWM: period={info['period_ns']}ns (actual {lpg['actual_period_ns']}ns, "
        f"{lpg['freq_khz']}kHz, {lpg['bits']}-bit, glitch {lpg['glitch_ns']}ns/{lpg['glitch_pct']}%)"
    )
    print(
        f"Profiles: default={info['default_profile']}, "
        f"quiet_min={info['quiet']['min_fan_pct']}%, perf_min={info['performance']['min_fan_pct']}%"
    )
    if info["debounce"]["enabled"]:
        deb = info["debounce"]
        print(
            f"Debounce: {deb['debounce_ticks']} ticks ({deb['debounce_seconds']}s), "
            f"bypass CPU>={deb['bypass_cpu_c']}C GPU>={deb['bypass_gpu_c']}C"
        )
    else:
        print("Debounce: disabled")
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    a = Path(args.orig).read_bytes()
    b = Path(args.patched).read_bytes()
    if len(a) != len(b):
        print(f"Size differs: {len(a)} vs {len(b)}", file=sys.stderr)
        return 1
    ranges: list[list[int]] = []
    for idx in range(len(a)):
        if a[idx] != b[idx]:
            if not ranges or idx > ranges[-1][1] + 1:
                ranges.append([idx, idx])
            else:
                ranges[-1][1] = idx
    total = sum(end - start + 1 for start, end in ranges)
    print(f"Total changed bytes: {total} across {len(ranges)} contiguous range(s)")
    for start, end in ranges:
        length = end - start + 1
        print(f"  0x{start:06x}..0x{end:06x} ({length}B)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Radxa Dragon Q8B ADSP fan control firmware patcher")
    sub = parser.add_subparsers(dest="command", required=True)

    p_insp = sub.add_parser("inspect", help="Print decoded fan config and verify hashes")
    p_insp.add_argument("input", help="Path to qcadsp8280.mbn")
    p_insp.set_defaults(func=cmd_inspect)

    p_ver = sub.add_parser("verify", help="Verify all 26 ELF segment SHA-384 hashes")
    p_ver.add_argument("input", help="Path to qcadsp8280.mbn")
    p_ver.set_defaults(func=cmd_verify)

    p_diff = sub.add_parser("diff", help="Show byte diff ranges between two firmware images")
    p_diff.add_argument("orig")
    p_diff.add_argument("patched")
    p_diff.set_defaults(func=cmd_diff)

    p_pat = sub.add_parser("patch", help="Patch qcadsp8280.mbn with zero-RPM floor and debounce")
    p_pat.add_argument("-i", "--input", required=True, help="Original qcadsp8280.mbn path")
    p_pat.add_argument("-o", "--output", required=True, help="Output patched .mbn path")
    p_pat.add_argument("--period-ns", type=int, default=DEFAULT_PERIOD_NS, help="PWM period in ns (default: 27000 for 37.57kHz 9-bit anti-twitch; 40000 keeps stock 6-bit)")
    p_pat.add_argument("--quiet-base-duty-ns", type=int, default=None, help="Quiet 0%% duty_ns (default: matches --period-ns)")
    p_pat.add_argument("--perf-base-duty-ns", type=int, default=None, help="Performance 0%% duty_ns (default: matches --period-ns)")
    p_pat.add_argument("--default-profile", choices=("quiet", "performance"), default=None)
    p_pat.add_argument("--perf-cpu-start", type=float, default=None)
    p_pat.add_argument("--perf-cpu-full", type=float, default=None)
    p_pat.add_argument("--perf-gpu-start", type=float, default=None)
    p_pat.add_argument("--perf-gpu-full", type=float, default=None)
    p_pat.add_argument("--quiet-cpu-start", type=float, default=None)
    p_pat.add_argument("--quiet-cpu-full", type=float, default=None)
    p_pat.add_argument("--quiet-gpu-start", type=float, default=None)
    p_pat.add_argument("--quiet-gpu-full", type=float, default=None)
    p_pat.add_argument("--perf-ramp-up", type=int, default=None)
    p_pat.add_argument("--perf-ramp-down", type=int, default=None)
    p_pat.add_argument("--quiet-ramp-up", type=int, default=None)
    p_pat.add_argument("--quiet-ramp-down", type=int, default=None)
    p_pat.add_argument("--no-debounce", action="store_true", help="Patch curves only without Hexagon hook")
    p_pat.add_argument("--debounce-sec", type=float, default=5.0, help="Sustained seconds above threshold before starting fan (default: 5.0)")
    p_pat.add_argument("--bypass-cpu-c", type=float, default=65.0, help="Immediate debounce bypass CPU temp in C (default: 65.0)")
    p_pat.add_argument("--bypass-gpu-c", type=float, default=58.0, help="Immediate debounce bypass GPU temp in C (default: 58.0)")
    p_pat.add_argument("--assemble", action="store_true", help="Re-assemble asm/debounce_hook.s with llvm-mc and assert exact match")
    p_pat.add_argument("--llvm-mc", default="llvm-mc-19", help="llvm-mc executable name")
    p_pat.add_argument("--self-sign", action="store_true", help="Replace signature/certs with a fresh ECDSA-P384 test chain")
    p_pat.add_argument("--allow-unknown", action="store_true", help="Skip strict stock SHA-256 check")
    p_pat.set_defaults(func=cmd_patch)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        return args.func(args)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
