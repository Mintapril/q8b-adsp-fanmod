#!/usr/bin/env python3
"""Unit tests and Hexagon V68 micro-simulator for q8b_fanmod."""

from __future__ import annotations

import hashlib
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import q8b_fanmod as mod

STOCK_CANDIDATES = [
    Path("/var/backups/q8b-adsp-fanmod/qcadsp8280.mbn.orig"),
    Path("/lib/firmware/qcom/sc8280xp/radxa/dragon-q8b/qcadsp8280.mbn"),
]


def find_stock() -> Path | None:
    for cand in STOCK_CANDIDATES:
        if cand.is_file():
            data = cand.read_bytes()
            if hashlib.sha256(data).hexdigest() == mod.STOCK_0244_SHA256:
                return cand
    return None


def sxt(val: int, bits: int) -> int:
    sign = 1 << (bits - 1)
    return (val & (sign - 1)) - (val & sign)


def u32(val: int) -> int:
    return val & 0xFFFFFFFF


def i32(val: int) -> int:
    return sxt(val & 0xFFFFFFFF, 32)


def sim_debounce_hook(
    hook_bytes: bytes,
    params: tuple[int, int, int],
    *,
    base_duty_ns: int,
    raw_target: int,
    cpu_deci_c: int,
    gpu_deci_c: int,
    current_duty_ns: int,
    state_counter: int,
) -> tuple[int, int]:
    """Execute the actual emitted Hexagon V68 packets of debounce_hook."""
    assert len(hook_bytes) % 4 == 0
    regs = [0] * 32
    mem: dict[int, int] = {}
    pred = [0] * 4

    def write_word(addr: int, val: int) -> None:
        mem[addr & 0xFFFFFFFF] = u32(val)

    def read_word(addr: int) -> int:
        return mem.get(addr & 0xFFFFFFFF, 0)

    prof_va = 0x6012C6DC
    sp_init = 0x60300000
    regs[0] = prof_va
    regs[1] = u32(cpu_deci_c)
    regs[2] = u32(gpu_deci_c)
    regs[29] = sp_init
    regs[30] = 0x60300100
    regs[31] = 0xDEADBEEF

    write_word(prof_va + 0x8, base_duty_ns)
    write_word(mod.HOOK_CFG_VA + 0x0, params[0])
    write_word(mod.HOOK_CFG_VA + 0x4, params[1])
    write_word(mod.HOOK_CFG_VA + 0x8, params[2])
    write_word(0x602210B4, current_duty_ns)
    write_word(mod.HOOK_STATE_VA, state_counter)

    pc = mod.HOOK_VA
    end_va = mod.HOOK_VA + len(hook_bytes)
    steps = 0
    called_orig = False

    while pc != 0xDEADBEEF:
        steps += 1
        assert steps < 100, "Simulation loop exceeded step limit"
        assert mod.HOOK_VA <= pc < end_va, f"PC out of bounds: {hex(pc)}"

        packet: list[int] = []
        pkt_va = pc
        while True:
            word = struct.unpack_from("<I", hook_bytes, pc - mod.HOOK_VA)[0]
            packet.append(word)
            pc += 4
            if ((word >> 14) & 3) in (0, 3):
                break

        immext = None
        next_pc = pc
        new_regs: dict[int, int] = {}
        new_mem: dict[int, int] = {}
        new_pred: dict[int, int] = {}

        def get_r(idx: int) -> int:
            return regs[idx]

        for word in packet:
            if (word >> 28) == 0 and ((word >> 14) & 3) != 0:
                immext = ((((word >> 16) & 0xFFF) << 14) | (word & 0x3FFF)) << 6
                continue

            if word == 0xA09DC003:
                assert immext is None
                write_word(regs[29] - 8, regs[31])
                write_word(regs[29] - 4, regs[30])
                new_regs[30] = regs[29] - 8
                new_regs[29] = regs[29] - 8 - 0x18
            elif word == 0x961EC01E:
                fp = regs[30]
                next_pc = read_word(fp)
                new_regs[30] = read_word(fp + 4)
                new_regs[29] = fp + 8
            elif (word & 0xFC000000) == 0x58000000 and ((word >> 25) & 1) == 1:
                r22 = (((word >> 16) & 0x1FF) << 13) | ((word >> 1) & 0x1FFF)
                r22 = sxt(r22, 22)
                target = pkt_va + r22 * 4
                assert target == 0x600416C0, f"Unexpected call target {hex(target)}"
                assert regs[0] == prof_va
                assert i32(regs[1]) == cpu_deci_c
                assert i32(regs[2]) == gpu_deci_c
                new_regs[0] = u32(raw_target)
                called_orig = True
            elif word == 0xA79E60FF:
                new_mem[regs[30] - 0x4] = regs[0]
            elif word == 0xA79EE1FE:
                new_mem[regs[30] - 0x8] = regs[1]
            elif word == 0xA79EE2FD:
                new_mem[regs[30] - 0xC] = regs[2]
            elif word == 0x979EFFE3:
                new_regs[3] = read_word(regs[30] - 0x4)
            elif word == 0x979E7FC1:
                new_regs[1] = read_word(regs[30] - 0x8)
            elif word == 0x979EFFA2:
                new_regs[2] = read_word(regs[30] - 0xC)
            elif word == 0x9183C044:
                new_regs[4] = read_word(regs[3] + 0x8)
            elif word == 0x00560157:
                new_regs[6] = read_word(regs[5] + 0x0)
                new_regs[7] = read_word(regs[5] + 0x4)
            elif word == 0x91854048:
                new_regs[8] = read_word(regs[5] + 0x8)
            elif (word & 0xFFE0C000) == 0x4980C000:
                assert immext is not None
                rd = word & 0x1F
                off = (word >> 5) & 0x3F
                new_regs[rd] = read_word(immext + off)
            elif (word & 0xFFF0C000) == 0x4880C000:
                assert immext is not None
                rs = (word >> 8) & 0x1F
                off = word & 0x3F
                new_mem[immext + off] = regs[rs]
            elif word == 0x7800C405:
                assert immext is not None
                new_regs[5] = immext + 0x20
            elif word == 0x7800C005:
                new_regs[5] = 0
            elif word == 0x70644000:
                new_regs[0] = regs[4]
            elif word == 0xB009C029:
                new_regs[9] = u32(regs[9] + 1)
            elif word == 0x1544C034:
                p0_val = 1 if u32(regs[4]) > u32(regs[0]) else 0
                new_pred[0] = p0_val
                if not p0_val:
                    next_pc = pkt_va + 0x34 * 2
            elif word == 0x14C7C11C:
                p0_val = 1 if i32(regs[7]) > i32(regs[1]) else 0
                new_pred[0] = p0_val
                if not p0_val:
                    next_pc = pkt_va + 0x1C * 2
            elif word == 0xF2484200:
                new_pred[0] = 1 if i32(regs[8]) > i32(regs[2]) else 0
            elif word == 0x5C20C81A:
                if not new_pred[0]:
                    next_pc = pkt_va + 0x1A * 2
            elif word == 0xF2644A00:
                new_pred[0] = 1 if u32(regs[4]) > u32(regs[10]) else 0
            elif word == 0x5C00C812:
                if new_pred[0]:
                    next_pc = pkt_va + 0x12 * 2
            elif word == 0xF2664900:
                new_pred[0] = 1 if u32(regs[6]) > u32(regs[9]) else 0
            elif word == 0x5C20C80C:
                if not new_pred[0]:
                    next_pc = pkt_va + 0xC * 2
            else:
                raise AssertionError(f"Unhandled Hexagon word 0x{word:08x} at 0x{pkt_va:x}")
            immext = None

        for addr, val in new_mem.items():
            write_word(addr, val)
        for reg, val in new_regs.items():
            regs[reg] = u32(val)
        for p_idx, val in new_pred.items():
            pred[p_idx] = val
        pc = next_pc

    assert called_orig, "debounce_hook never called original 0x600416c0"
    assert regs[29] == sp_init, f"Stack pointer mismatch: {hex(regs[29])} vs {hex(sp_init)}"
    return regs[0], read_word(mod.HOOK_STATE_VA)


class TestDebounceHookSimulator(unittest.TestCase):
    def test_brief_spike_suppressed_and_reset(self) -> None:
        counter = 0
        for _ in range(24):
            out, counter = sim_debounce_hook(
                mod.HOOK_BYTES, (25, 650, 580),
                base_duty_ns=40000, raw_target=37000,
                cpu_deci_c=435, gpu_deci_c=310,
                current_duty_ns=40000, state_counter=counter,
            )
            self.assertEqual(out, 40000)
        self.assertEqual(counter, 24)
        out, counter = sim_debounce_hook(
            mod.HOOK_BYTES, (25, 650, 580),
            base_duty_ns=40000, raw_target=40000,
            cpu_deci_c=390, gpu_deci_c=310,
            current_duty_ns=40000, state_counter=counter,
        )
        self.assertEqual(out, 40000)
        self.assertEqual(counter, 0)

    def test_sustained_load_starts_on_tick_25(self) -> None:
        counter = 0
        for tick in range(1, 25):
            out, counter = sim_debounce_hook(
                mod.HOOK_BYTES, (25, 650, 580),
                base_duty_ns=40000, raw_target=30000,
                cpu_deci_c=500, gpu_deci_c=330,
                current_duty_ns=40000, state_counter=counter,
            )
            self.assertEqual(out, 40000)
            self.assertEqual(counter, tick)
        out, counter = sim_debounce_hook(
            mod.HOOK_BYTES, (25, 650, 580),
            base_duty_ns=40000, raw_target=30000,
            cpu_deci_c=500, gpu_deci_c=330,
            current_duty_ns=40000, state_counter=counter,
        )
        self.assertEqual(out, 30000)
        self.assertEqual(counter, 25)

    def test_cpu_and_gpu_emergency_bypass(self) -> None:
        out, counter = sim_debounce_hook(
            mod.HOOK_BYTES, (25, 650, 580),
            base_duty_ns=40000, raw_target=0,
            cpu_deci_c=650, gpu_deci_c=300,
            current_duty_ns=40000, state_counter=0,
        )
        self.assertEqual(out, 0)
        self.assertEqual(counter, 25)
        out, counter = sim_debounce_hook(
            mod.HOOK_BYTES, (25, 650, 580),
            base_duty_ns=40000, raw_target=0,
            cpu_deci_c=300, gpu_deci_c=580,
            current_duty_ns=40000, state_counter=0,
        )
        self.assertEqual(out, 0)
        self.assertEqual(counter, 25)

    def test_already_spinning_skips_debounce(self) -> None:
        out, counter = sim_debounce_hook(
            mod.HOOK_BYTES, (25, 650, 580),
            base_duty_ns=40000, raw_target=36000,
            cpu_deci_c=430, gpu_deci_c=300,
            current_duty_ns=38000, state_counter=0,
        )
        self.assertEqual(out, 36000)
        self.assertEqual(counter, 25)

    def test_negative_temps_use_signed_compare(self) -> None:
        out, counter = sim_debounce_hook(
            mod.HOOK_BYTES, (25, 650, 580),
            base_duty_ns=40000, raw_target=36000,
            cpu_deci_c=-50, gpu_deci_c=360,
            current_duty_ns=40000, state_counter=0,
        )
        self.assertEqual(out, 40000)
        self.assertEqual(counter, 1)

    def test_zero_debounce_disables_delay(self) -> None:
        out, counter = sim_debounce_hook(
            mod.HOOK_BYTES, (0, 650, 580),
            base_duty_ns=40000, raw_target=35000,
            cpu_deci_c=430, gpu_deci_c=300,
            current_duty_ns=40000, state_counter=0,
        )
        self.assertEqual(out, 35000)
        self.assertEqual(counter, 0)

    def test_oversized_counter_clamps_safely(self) -> None:
        out, counter = sim_debounce_hook(
            mod.HOOK_BYTES, (25, 650, 580),
            base_duty_ns=40000, raw_target=35000,
            cpu_deci_c=430, gpu_deci_c=300,
            current_duty_ns=40000, state_counter=999,
        )
        self.assertEqual(out, 35000)
        self.assertEqual(counter, 25)


class TestFirmwarePatcherIntegration(unittest.TestCase):
    def test_patch_and_verify_with_stock_firmware(self) -> None:
        stock = find_stock()
        if stock is None:
            self.skipTest("Stock qcadsp8280.mbn (0.2.44) not available locally")
        with tempfile.TemporaryDirectory() as td:
            script = str(Path(__file__).resolve().parent / "q8b_fanmod.py")
            out_curve = Path(td) / "curve-40k.mbn"
            out_v2 = Path(td) / "v2-40k.mbn"
            out_v3 = Path(td) / "v3-27k.mbn"
            out_v3_nollvm = Path(td) / "v3-27k-nollvm.mbn"

            subprocess.run(
                [sys.executable, script, "patch", "-i", str(stock), "-o", str(out_curve), "--period-ns", "40000", "--no-debounce"],
                check=True,
            )
            self.assertEqual(
                hashlib.sha256(out_curve.read_bytes()).hexdigest(),
                "aebc424e0053c45e52694978ff1ce2c1462666b81c2996c27036f1648f6f4308",
            )

            subprocess.run(
                [sys.executable, script, "patch", "-i", str(stock), "-o", str(out_v2), "--period-ns", "40000", "--assemble"],
                check=True,
            )
            self.assertEqual(
                hashlib.sha256(out_v2.read_bytes()).hexdigest(),
                "c4267d820a307a3c898a40aecbd752a4aa3496c855ad2b342f0a59271986db4b",
            )

            subprocess.run(
                [sys.executable, script, "patch", "-i", str(stock), "-o", str(out_v3), "--assemble"],
                check=True,
            )
            subprocess.run(
                [sys.executable, script, "patch", "-i", str(stock), "-o", str(out_v3_nollvm)],
                check=True,
            )
            v3_sha = hashlib.sha256(out_v3.read_bytes()).hexdigest()
            self.assertEqual(hashlib.sha256(out_v3_nollvm.read_bytes()).hexdigest(), v3_sha)
            info = mod.inspect_firmware(out_v3.read_bytes())
            self.assertEqual(info["hash_errors"], [])
            self.assertEqual(info["period_ns"], 27000)
            self.assertEqual(info["lpg_mode"]["bits"], 9)
            self.assertEqual(info["lpg_mode"]["max_val"], 511)
            self.assertEqual(info["lpg_mode"]["actual_period_ns"], 26614)
            self.assertEqual(info["quiet"]["base_duty_ns"], 27000)
            self.assertEqual(info["quiet"]["ramp_up_ns"], 202)
            self.assertEqual(info["quiet"]["ramp_down_ns"], 162)
            self.assertEqual(info["performance"]["base_duty_ns"], 27000)
            self.assertEqual(info["performance"]["ramp_up_ns"], 810)
            self.assertEqual(info["performance"]["ramp_down_ns"], 54)
            self.assertTrue(info["debounce"]["enabled"])
            self.assertEqual(info["debounce"]["debounce_ticks"], 25)
            self.assertEqual(info["debounce"]["bypass_cpu_c"], 65.0)
            self.assertEqual(info["debounce"]["bypass_gpu_c"], 58.0)
            subprocess.run([sys.executable, script, "verify", str(out_v3)], check=True)
            subprocess.run([sys.executable, script, "diff", str(stock), str(out_v3)], check=True)


class TestLpgModeSelector(unittest.TestCase):
    def test_stock_40k_is_6bit_and_27k_is_9bit(self) -> None:
        m40 = mod.predict_lpg_mode(40000)
        self.assertEqual(m40["bits"], 6)
        self.assertEqual(m40["actual_period_ns"], 39375)
        self.assertEqual(m40["glitch_pct"], 1.562)

        m27 = mod.predict_lpg_mode(27000)
        self.assertEqual(m27["bits"], 9)
        self.assertEqual(m27["actual_period_ns"], 26614)
        self.assertEqual(m27["glitch_ns"], 52.0)
        self.assertEqual(m27["glitch_pct"], 0.195)
        self.assertGreater(m27["freq_khz"], 37.0)

        m80 = mod.predict_lpg_mode(80000)
        self.assertEqual(m80["bits"], 9)
        self.assertEqual(m80["actual_period_ns"], 79843)


if __name__ == "__main__":
    unittest.main(verbosity=2)
