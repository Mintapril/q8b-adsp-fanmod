# q8b-adsp-fanmod

Native ADSP firmware (`qcadsp8280.mbn`) fan-control patcher for the **Radxa Dragon Q8B (Snapdragon 8cx Gen 3 / SC8280XP)** — adds a true **0% zero-RPM idle floor**, a **5-second Hexagon V68 anti-flutter debounce hook**, and a **37.57 kHz 9-bit LPG anti-twitch period** directly inside `radxa_fanctl`, with no Linux daemon required.

[中文说明 (README_zh.md)](README_zh.md) · [Technical Analysis](docs/TECHNICAL_ANALYSIS.md) · [Disclaimer & Recovery](docs/DISCLAIMER.md) · [License](LICENSE)

> **Warning**: Modifying ADSP fan-control firmware changes active thermal behavior and relies on your unit's TrustZone policy. Read [docs/DISCLAIMER.md](docs/DISCLAIMER.md) first (including the `tsens_all` crash note and SPMI ownership warning). No proprietary `.mbn` firmware binary is redistributed in this repository; patch images are built deterministically from your own local `qcadsp8280.mbn`.

## What It Changes

On stock `radxa-firmware-sc8280xp` `0.2.44`, `radxa_fanctl` never stops the fan (`37.5%` / `pwm1=96` minimum in default `performance`, `12.5%` / `pwm1=32` in `quiet`), reacts immediately to brief per-core temperature spikes above `42 °C` CPU / `35 °C` GPU, and drives `LPG ch3` at `period_ns = 40000` (6-bit, `max=63`), which leaves a `1/64 = 1.562%` (`615.2 ns`) residual pulse that can periodically kick-start the fan every few seconds even at `pwm1=0`.

1. **Zero-RPM Floor (Data Table)**: Sets `base_duty_ns = period_ns` (inverted 0% fan speed) for both `quiet` and `performance` while keeping all stock temperature endpoints, sensors, and fault logic unchanged.
2. **37.57 kHz 9-Bit Anti-Twitch Period (`--period-ns 27000`, default)**: Changes `fanctl_cfg.period_ns` from `40000` (6-bit, `615.2 ns` residual pulse) to `27000` (actual `26615 ns` / `37.57 kHz` ultrasonic, 9-bit `max=511`, `52.0 ns / 0.195%` residual pulse — **12× narrower**), scaling `ramp_up_ns`/`ramp_down_ns` proportionally to preserve stock ramp timing. Uses only ADSP-owned `LPG ch3` (`0x2eb`) with zero extra assembly hooks.
3. **Native 5-Second Debounce Hook (Hexagon V68, 148 B)**: Hooks `call 0x600416c0` at `0x60041234` (AUTO mode only) with a tiny state machine in `PH[15]` (`0x60160800`):
   - Keeps the fan at `0%` until temperature stays above the start threshold for `5.0 s` (`25 × 200 ms`).
   - Resets immediately if temperature drops back below threshold.
   - Bypasses debounce immediately when `CPU >= 65.0 °C` or `GPU >= 58.0 °C`.
   - Never interrupts an already-spinning fan (`current_duty_ns < base_duty_ns`), preserving smooth ramp-down.
   - Leaves `MANUAL`, `FULL_SPEED`, and sensor-fault emergency paths untouched.
4. **SHA-384 Hash Table Update**: Recomputes `PH[0]` and `PH[15]` SHA-384 entries in `PH[1]` (plus optional `--self-sign` test chain).

## Quick Start

```bash
# Inspect your stock firmware, predicted LPG mode, and all 26 ELF segment hashes
python3 tools/q8b_fanmod.py inspect /lib/firmware/qcom/sc8280xp/radxa/dragon-q8b/qcadsp8280.mbn

# Run unit tests and Hexagon V68 micro-simulator
python3 tools/test_q8b_fanmod.py

# Build the default patched copy locally (27000ns 9-bit + 0% + 5s debounce, no LLVM needed)
python3 tools/q8b_fanmod.py patch \
  -i /lib/firmware/qcom/sc8280xp/radxa/dragon-q8b/qcadsp8280.mbn \
  -o /tmp/qcadsp8280-patched.mbn

# Install atomically, back up originals, rebuild initrd (requires reboot)
sudo tools/install.sh
sudo reboot
```

Useful flags:
- `--assemble` (requires `llvm-mc-19`) — re-assemble `asm/debounce_hook.s` from source and assert byte-for-byte identity.
- `--period-ns 40000` — keep the stock 6-bit 25.4 kHz PWM period (reproduces `v1`/`v2` checksums byte-for-byte).
- `--no-debounce` — curve-only patching without the Hexagon hook.
- `--default-profile quiet` — boot into `quiet` profile instead of `performance`.

## Rollback

```bash
sudo /var/backups/q8b-adsp-fanmod/restore.sh
sudo reboot
```

## Layout

- `asm/debounce_hook.s` — Hexagon V68 assembly source for the native debounce hook.
- `tools/q8b_fanmod.py` — Zero-dependency patcher, verifier, LPG mode predictor, inspector, and diff tool.
- `tools/test_q8b_fanmod.py` — Unit tests, LPG predictor tests, and packet-level Hexagon V68 micro-simulator.
- `tools/install.sh` — Safe installer with backups, `restore.sh`, and `update-initramfs`.
- `manifest/qcadsp8280_0.2.44.json` — Reproducible offsets, SPMI ownership notes, and SHA-256 checksums.
- `docs/TECHNICAL_ANALYSIS.md` — Reverse-engineering notes, TrustZone matrix, SPMI ownership audit, LPG twitch root cause, and test logs.
- `docs/DISCLAIMER.md` — Bilingual disclaimer, `tsens_all` crash warning, and recovery guide.

## Verification Status

- **Default `v1.1.0` build (`27000 ns` 9-bit + 0% + 5s debounce, `cde446ba...`, 254 changed bytes)**: **cold-boot verified on hardware** with no `modprobe` blacklist (`pwm1=0`, `pwm_value=511`, `actual_period_ns=26615` / `37.57 kHz`, `eb41=07 eb42=00 eb44=ff eb45=01 eb46=80`, `fault_count=0`, `tx=rx=625`, `0` failed units; live A/B confirmed zero idle twitching and smooth, whine-free 19% spin; 1.5 s E-core spike and double-pulse stayed `pwm1=0`, 8 s load started at `+5.08 s`, `>=65 °C` burst bypassed in `0.20 s`, `FULL_SPEED`/`MANUAL`/`AUTO` verified; audio, CDSP, VPU, NVMe, and `eth0` healthy).
- Earlier `--period-ns 40000` builds (`v1.0.0` `c4267d82...`, curve-only `aebc424e...`): remain byte-for-byte reproducible and cold-boot verified.

## License

MIT License for all original code, assembly source, manifests, and documentation — see [LICENSE](LICENSE). No proprietary Qualcomm/Radxa firmware binaries are redistributed.
