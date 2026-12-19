# q8b-adsp-fanmod

Native ADSP firmware (`qcadsp8280.mbn`) fan-control patcher for the **Radxa Dragon Q8B (Snapdragon 8cx Gen 3 / SC8280XP)** — adds a true **0% zero-RPM idle floor** and a **5-second Hexagon V68 anti-flutter debounce hook** directly inside `radxa_fanctl`, with no Linux daemon required.

[中文说明 (README_zh.md)](README_zh.md) · [Technical Analysis](docs/TECHNICAL_ANALYSIS.md) · [Disclaimer & Recovery](docs/DISCLAIMER.md) · [License](LICENSE)

> **Warning**: Modifying ADSP fan-control firmware changes active thermal behavior and relies on your unit's TrustZone policy. Read [docs/DISCLAIMER.md](docs/DISCLAIMER.md) first. No proprietary `.mbn` firmware binary is redistributed in this repository; patch images are built deterministically from your own local `qcadsp8280.mbn`.

## What It Changes

On stock `radxa-firmware-sc8280xp` `0.2.44`, `radxa_fanctl` never stops the fan (`37.5%` / `pwm1=96` minimum in default `performance`, `12.5%` / `pwm1=32` in `quiet`) and reacts immediately to brief per-core temperature spikes above `42 °C` CPU / `35 °C` GPU.

1. **Zero-RPM Floor (Data Table)**: Sets `base_duty_ns = 40000` (inverted 0% fan speed) for both `quiet` and `performance` while keeping all stock temperature endpoints, ramp rates, sensors, and fault logic unchanged.
2. **Native 5-Second Debounce Hook (Hexagon V68, 148 B)**: Hooks `call 0x600416c0` at `0x60041234` (AUTO mode only) with a tiny state machine in `PH[15]` (`0x60160800`):
   - Keeps the fan at `0%` until temperature stays above the start threshold for `5.0 s` (`25 × 200 ms`).
   - Resets immediately if temperature drops back below threshold.
   - Bypasses debounce immediately when `CPU >= 65.0 °C` or `GPU >= 58.0 °C`.
   - Never interrupts an already-spinning fan (`current_duty_ns < base_duty_ns`), preserving smooth ramp-down.
   - Leaves `MANUAL`, `FULL_SPEED`, and sensor-fault emergency paths untouched.
3. **SHA-384 Hash Table Update**: Recomputes `PH[0]` and `PH[15]` SHA-384 entries in `PH[1]` (plus optional `--self-sign` test chain).

## Quick Start

```bash
# Inspect your stock firmware and verify all 26 ELF segment hashes
python3 tools/q8b_fanmod.py inspect /lib/firmware/qcom/sc8280xp/radxa/dragon-q8b/qcadsp8280.mbn

# Run unit tests and Hexagon V68 micro-simulator
python3 tools/test_q8b_fanmod.py

# Build a custom patched copy locally (no LLVM needed)
python3 tools/q8b_fanmod.py patch \
  -i /lib/firmware/qcom/sc8280xp/radxa/dragon-q8b/qcadsp8280.mbn \
  -o /tmp/qcadsp8280-patched.mbn \
  --debounce-sec 5.0 --bypass-cpu-c 65.0 --bypass-gpu-c 58.0

# Install atomically, back up originals, rebuild initrd (requires reboot)
sudo tools/install.sh
sudo reboot
```

Pass `--assemble` (with `llvm-mc-19` installed) to re-assemble `asm/debounce_hook.s` from source and assert byte-for-byte identity. Pass `--no-debounce` for curve-only patching (`52` changed bytes).

## Rollback

```bash
sudo /var/backups/q8b-adsp-fanmod/restore.sh
sudo reboot
```

## Layout

- `asm/debounce_hook.s` — Hexagon V68 assembly source for the native debounce hook.
- `tools/q8b_fanmod.py` — Zero-dependency patcher, verifier, inspector, and diff tool.
- `tools/test_q8b_fanmod.py` — Unit tests and packet-level Hexagon V68 micro-simulator.
- `tools/install.sh` — Safe installer with backups, `restore.sh`, and `update-initramfs`.
- `manifest/qcadsp8280_0.2.44.json` — Reproducible offsets and SHA-256 checksums.
- `docs/TECHNICAL_ANALYSIS.md` — Reverse-engineering notes, TrustZone matrix, and test logs.
- `docs/DISCLAIMER.md` — Bilingual disclaimer and recovery guide.

## Verification Status

- Curve-only build (`aebc424e...`): **cold-boot verified on hardware** (idle `pwm1=0`, `pwm_value=63`, `fault_count=0`, smooth load ramp-up and decay; audio, CDSP, VPU, NVMe, and network healthy).
- Curve + 5s debounce build (`c4267d82...`): **cold-boot verified on hardware** (1.5 s 8-core spike to `53.7 °C` stayed `pwm1=0`; sustained 6-core load waited `5.03 s` before ramping to `pwm1=99` and decaying smoothly to `0`; burst hitting `65.8 °C` bypassed debounce in `0.15 s`; `fault_count=0`, `0` failed units; audio, CDSP, VPU, NVMe, and `eth0` healthy). Deterministic output verified both with and without `--assemble`.

## License

MIT License for all original code, assembly source, manifests, and documentation — see [LICENSE](LICENSE). No proprietary Qualcomm/Radxa firmware binaries are redistributed.
