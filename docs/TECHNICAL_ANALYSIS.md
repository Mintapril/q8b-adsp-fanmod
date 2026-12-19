# Technical Analysis: Radxa Dragon Q8B ADSP Fan Control (`radxa_fanctl`)

Baseline firmware: `radxa-firmware-sc8280xp` `0.2.44`
File: `/lib/firmware/qcom/sc8280xp/radxa/dragon-q8b/qcadsp8280.mbn`
Size: `14,668,364` bytes | SHA-256: `dee099c47bbf3e2b477200d541832cc251b532b8b55517a85de7154bf80cb2b8`
Hardware: Radxa Dragon Q8B (`SC8280XP`, DMI `V1.311`), kernel `7.0.11-10-qcom`, BIOS `6.0.261015.BOOT.MXF.1.1.c1-00167-MAKENA-1`

## 1. Control Formula & Data Tables (`PH[15]`)

`radxa_fanctl` runs inside the ADSP `charger_process` User PD (`PH[15]` RX at `0x60000000`, `PH[16]` RW at `0x60161000`, `PH[17]` RW `.sdata` at `0x60237000`). The MOSFET `Q20` on `J6` pin 3 inverts the PMC8280C LPG channel 3 output (`period_ns = 40000`, 25 kHz): `duty_ns = 40000` is fan **0% (off)**, `duty_ns = 0` is fan **100% (full speed)**.

Core calculation (`0x600416c0` and `0x60041ac0`):

```text
cpu_ratio = clamp((T_cpu_deci_c - cpu_start) * 1000 / (cpu_full - cpu_start), 0, 1000)
gpu_ratio = clamp((T_gpu_deci_c - gpu_start) * 1000 / (gpu_full - gpu_start), 0, 1000)
ratio     = max(cpu_ratio, gpu_ratio)
target_ns = base_duty_ns * (1000 - ratio) / 1000
```

Slew-rate limiter (`0x600417c0`) moves `current_duty_ns` (`0x602210b4`) toward `target_ns` by `ramp_up_ns` (decreasing `duty_ns`, speeding up) or `ramp_down_ns` (increasing `duty_ns`, slowing down) every `200 ms` tick.

| Struct | File Offset | Key Fields (Stock `0.2.44`) |
|---|---|---|
| `cpu_sensors[16]` | `0x642658` | 16 per-core TSENS IDs: `(0,1..8)` = `cpu0-0..7-0`, `(1,1..8)` = `cpu0-1..7-1` |
| `gpu_sensors[8]` | `0x642698` | 8 GPU TSENS IDs: `(2,1..4)` = `gpuss-0..3`, `(3,1..4)` = `gpuss-4..7` |
| `profile[0]` (`quiet`) | `0x6426b8` | `base=35000` (12.5%), CPU `45.0–75.0 °C`, GPU `38.0–70.0 °C`, ramp up/down `300 / 240 ns/200ms` |
| `profile[1]` (`performance`) | `0x6426dc` | `base=25000` (37.5%), CPU `42.0–60.0 °C`, GPU `35.0–55.0 °C`, ramp up/down `1200 / 80 ns/200ms` |
| `fanctl_cfg` | `0x642700` | `pwm_ch=3`, `period_ns=40000`, `poll_us=200000`, `fault_threshold=10`, `default_profile=1` |

Because `radxa_fanctl` monitors all 16 **per-core** sensors rather than `cluster*`, brief background tasks cause transient single-core spikes over `42.0 °C`, briefly waking the fan even when idle temperature is `~29–34 °C`.

## 2. TrustZone MBNv6 Verification Matrix

`PH[1]` (file offset `0x1000`, size `0x1df0`) contains an MBNv6 header, 120-byte metadata, 26 × 48-byte SHA-384 segment hashes (`0x10a8..0x1587`), a 104-byte ECDSA-P384 DER signature (`0x1588..0x15ef`), and a 3-certificate `Generated Test Root CA` chain (`0x15f0..0x1e01`, root fingerprint `95:9B:8D:05:...`, distinct from `QMC Attestation Root CA 4` used by `qcslpi8280.mbn`/`qcvss8280.mbn`/`qcdxkmsuc8280.mbn`).

Empirical test matrix via `remoteproc0` on Dragon Q8B (`V1.311`, BIOS `6.0.261015`):

| Variant | `PH[15]` Hash Table | ECDSA-P384 Sig | Result |
|---|---|---|---|
| Modified data without rehashing | Mismatch | Original | FAIL (`-22`, auth rejected) |
| Corrupted `PH[15]` hash slot (`0x1378`) | Mismatch | Original | FAIL (`-22`, auth rejected) |
| Valid hashes + corrupted sig byte (`0x15a0`) | Valid | Invalid | PASS (`adsp is now up`) |
| Valid hashes + fresh self-signed 3-cert chain | Valid | Self-signed | PASS (`adsp is now up`) |
| Valid hashes + original sig/certs (`rehash`) | Valid | Invalid for new hash | PASS (`adsp is now up`) |

Note: Hot-restarting `remoteproc0` in Linux `7.0.11-10-qcom` hits a 5-second GLINK timeout (`radxa_svc_glink`/`qcom-apm`/`ucsi_glink`) even on unmodified stock `qcadsp8280.mbn`. Because `radxa-firmware-sc8280xp` packs `qcadsp8280.mbn` into `/boot/initrd.img-7.0.11-10-qcom`, `update-initramfs -u` and a cold reboot are required for runtime activation.

## 3. Native Hexagon V68 Debounce Hook (`asm/debounce_hook.s`)

- **Callsite**: `0x60041234` (file `0x557234`), the sole callsite to `0x600416c0` and inside the `control_mode == AUTO` branch only (`FULL_SPEED`, `MANUAL`, and sensor-fault emergency paths are untouched). Replaces `call 0x600416c0` (`0x5a00c246`) with `call 0x60160800` (`0x5a23fae6`).
- **Code cave**: `0x60160800..0x60160893` (148 bytes), within `PH[15]`'s existing zero-padded `memsz = 0x161000` RX page (`filesz` expanded from `0x1607a4` to `0x160900`; `PH[0]` and `PH[15]` SHA-384 slots recomputed).
- **Config block**: `0x601608e0..0x601608eb` (12 bytes): `debounce_ticks` (default `25` = `5.0 s`), `bypass_cpu_deci_c` (default `650` = `65.0 °C`), `bypass_gpu_deci_c` (default `580` = `58.0 °C`).
- **State word**: `0x60237f00` (4 bytes) in `PH[17]` (`0x60237000..0x60238000`, `filesz = 0x78`, `memsz = 0x1000`). Static disassembly of `PH[15]` (`299,197` decoded non-`<unknown>` instructions across `344,659` address lines) and word scans of `PH[15..18]` confirm `gp = 0x60237000`, `.sbss` is 0 bytes (`0x60237080..0x60237080`), real `gp` offsets max at `0x60` (ignoring ASCII data at `0x60154ea0`), and zero accesses touch `0x60237080..0x60237fff` (the single literal `r17 = ##0x602378bf` at `0x600d71d0` is a negative-offset base pointer using `#-0x7fff..#-0x7fdf`, referencing `0x6022f8c0..0x6022f8e0` in `PH[16]` BSS).

State machine executed every `200 ms` tick under mutex `0x60221070`:

1. Call original `0x600416c0(profile_ptr, cpu_deci_c, gpu_deci_c)` -> `raw`.
2. If `raw >= base_duty_ns` (cool): set `counter = 0`, return `raw`.
3. If `cpu_deci_c >= bypass_cpu` or `gpu_deci_c >= bypass_gpu` (signed compare): clamp `counter = debounce_ticks`, return `raw` immediately.
4. If `current_duty_ns < base_duty_ns` (already spinning): clamp `counter = debounce_ticks`, return `raw` immediately (no stutter during ramp-down).
5. Increment `counter`; if `counter < debounce_ticks`, store `counter` and return `base_duty_ns` (fan stays at 0%). Otherwise clamp `counter = debounce_ticks` and return `raw`.

## 4. Verification Results

- **Curve-only (`--no-debounce`, SHA-256 `aebc424e...`) — Cold-boot verified on hardware**:
  - Idle `fan_state`: `profile: performance`, `control_mode: 2`, `running: 1`, `fault_count: 0`, `cpu_temp_c: 28.8`, `gpu_temp_c: 27.8`, `target_duty_ns: 40000`, `pwm1=0`.
  - `pwm_state`: `period_ns: 40000`, `duty_ns: 40000`, `actual_period_ns: 39375`, `actual_duty_ns: 39375`, `pwm_value: 63` (inverted 0% fan speed).
  - 1-second 8-core load (`cpu_max` `30.5 °C` -> `50.3 °C`): `pwm1` ramped to `31`, then smoothly decayed `26 -> 20 -> 15 -> 10 -> 5 -> 1 -> 0` after load stopped.
  - Audio (`SC8280XPRadxaDr`), `cdsp`, `/dev/fastrpc-cdsp`, `/dev/video0`, `/dev/video1`, `eth0`, `nvme0`, and all `radxa_svc_glink` sensor nodes healthy; 0 failed systemd units.
- **Curve + 5s Hexagon Debounce (`c4267d82...`) — Cold-boot verified on hardware**:
  - Assembled with `llvm-mc-19 -triple=hexagon -mcpu=hexagonv68` (`--assemble` matches embedded bytes; default zero-dependency build produces identical SHA-256 `c4267d82...`).
  - Disassembled in-place inside the patched ELF via `llvm-objdump-19 -D --mattr=+v68` and verified 8/8 unit & Hexagon packet-level micro-simulator tests (`tools/test_q8b_fanmod.py`).
  - Cold boot: `remoteproc0: remote processor adsp is now up` (`size 14668364`), `cdsp` running, audio (`SC8280XPRadxaDr`), `/dev/fastrpc-cdsp`, `/dev/video0`, `/dev/video1`, `/dev/nvme0`, and `eth0` healthy; `0` failed systemd units; boot fan decayed cleanly from `pwm1=129` to `0` (`pwm_value=63`, `fault_count=0`, `emergency=0`).
  - **Test 1 (1.5 s 8-core spike)**: `cpu_max` hit `53.7 °C` (`>= 42 °C` from `0.26 s` to `1.51 s`), `pwm1` remained `0` throughout load and cooldown (`max_pwm=0`).
  - **Test 2 (7.5 s sustained 6-core load)**: `cpu_max` crossed `42 °C` at `0.26 s` and hovered at `50.0–57.4 °C`; `pwm1` stayed `0` until `5.29 s` (**`+5.03 s`**, matching `25 × 200 ms = 5.0 s`), ramped smoothly `8 -> 23 -> 31 -> 38 -> 46 -> 61 -> 69 -> 77 -> 84 -> 99`, and decayed linearly at the stock `80 ns / 200 ms` rate (`99 -> 59` during the `16 s` capture tail, then back to `0` with zero debounce stutter).
  - **Test 3 (high-temperature bypass)**: 8-core FP/int burst hit `65.8 °C` at `0.17 s` (`70.8 °C` at `0.32 s`); `pwm1` jumped to `8` at `0.32 s` (**`0.15 s`** after crossing `65 °C`, matching one `1200 ns` stock ramp step on the very next `200 ms` poll tick), then decayed back to `0` (`loop_count: 1149`, `fault_count: 0`).
  - **Test 4 (double-pulse counter reset)**: from `pwm1=0`, two `3.0 s` 6-core pulses (`max_cpu=52.7 °C` and `54.0 °C`, total hot time `6.0 s > 5.0 s`) separated by a `1.5 s` cool gap (`33.9–34.5 °C`) stayed `pwm1=0` throughout (`max_pwm=0`), proving the counter resets to `0` on cool ticks.
  - **Test 5 (already-spinning bypass)**: an earlier two-pulse run started while `pwm1=10` ramped immediately (`10 -> 125`), decayed smoothly during the cool gap (`125 -> 121`), and accelerated immediately on the second pulse (`121 -> 213`) with zero stutter.
