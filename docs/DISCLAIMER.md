# Disclaimer & Recovery Guide / 免责声明与恢复指南

## English

**Read carefully before modifying any system firmware or initramfs.**

1. **AS-IS / No Warranty**
   This software, Hexagon assembly hook, documentation, and patch tooling are
   provided **"AS IS"**, without warranty of any kind, express or implied,
   including merchantability, fitness for a particular purpose, or
   non-infringement.

2. **Hardware, Thermal & Data Risks**
   - Modifying ADSP fan-control firmware changes active cooling behavior.
     Improper thresholds, excessive debounce duration, or unexpected sensor
     failures can cause elevated SoC temperatures, thermal throttling, abrupt
     shutdown, reduced component lifespan, or hardware damage.
   - Always keep the emergency bypass thresholds (`--bypass-cpu-c`,
     `--bypass-gpu-c`) conservative and rely on the kernel/SoC hardware
     critical thermal trip (`105 °C`) only as a last-resort backstop.
   - Replacing `qcadsp8280.mbn` does **not** flash SPI NOR, modify UEFI/BIOS,
     or alter fused keys. However, if a board revision enables strict ECDSA
     signature enforcement in TrustZone, ADSP will refuse to boot (resulting in
     the fan defaulting to 100%, no audio, and loss of `radxa_svc_glink` until
     reverted).

3. **Known Firmware/Hardware Traps (Do NOT Trigger)**
   - Reading `/sys/kernel/debug/radxa_svc_glink/tsens_all` (opcode `0x33`) crashes
     ADSP `charger_process` (`EX:charger_process:0x3:radxa_svc_glink:0xb0:PC=0x6003`),
     detaching `hwmon` until reboot.
   - Do **not** issue SPMI writes to `PMC8280C GPIO_08` (`ppid=0x28f`) from ADSP
     firmware: PMIC Arbiter v5 assigns `GPIO_08` (`apid=433`) exclusively to
     `EE=0` (APPS/Linux), whereas ADSP runs as `EE=3` (which owns `LPG ch0..ch3`
     `0x2e8..0x2eb`). An experimental `GPIO_08` hook caused a boot hang/reset on
     hardware; it was removed completely in favor of the safe `period_ns=27000`
     9-bit LPG fix. If a future firmware edit ever prevents boot because
     `qcom_q6v5_pas` is inside `initrd`, pass `modprobe.blacklist=qcom_q6v5_pas`
     on the kernel command line to boot safely and run `restore.sh`.

4. **Security & TrustZone Note**
   On the tested Radxa Dragon Q8B (`DMI V1.311`, BIOS `6.0.261015`), TrustZone
   enforces the ELF segment **SHA-384 hash table** inside `PH[1]` (corrupted
   hashes or unhashed edits fail with `-EINVAL` / `-22`), while not rejecting a
   modified ECDSA-P384 signature or a self-signed certificate chain. This
   behavior may differ on other board revisions, manufacturing lots, or BIOS
   versions. **Never assume your unit has identical fuse settings.**

5. **Legal & Copyright Notice**
   - This repository does **not** redistribute `qcadsp8280.mbn` or any
     proprietary Qualcomm/Radxa binary firmware.
   - You are solely responsible for ensuring that modifying firmware on your
     own device complies with applicable laws, warranty terms, and licenses.

6. **Safe Rollback & Recovery**
   `tools/install.sh` backs up your original `qcadsp8280.mbn` and
   `initrd.img-<kver>` into `/var/backups/q8b-adsp-fanmod/` and generates
   `/var/backups/q8b-adsp-fanmod/restore.sh`.
   - If the patched firmware fails to start or behaves unexpectedly:
     ```bash
     sudo /var/backups/q8b-adsp-fanmod/restore.sh
     sudo reboot
     ```
   - `apt` upgrades of `radxa-firmware-sc8280xp` overwrite `qcadsp8280.mbn`.
     Re-run `tools/q8b_fanmod.py verify` after upgrades or hold the package if
     desired (`sudo apt-mark hold radxa-firmware-sc8280xp`).

---

## 中文声明

**在修改任何系统固件或 `initramfs` 之前，请务必完整阅读以下条款。**

1. **按现状提供（AS-IS）**
   本项目的所有脚本、Hexagon 汇编钩子、清单文件与文档均按**“现状”**提供，
   不附带任何明示或暗示的担保（包括适销性、特定用途适用性与不侵权担保）。
   使用本项目所产生的一切风险由使用者自行承担。

2. **硬件、散热与数据风险**
   - 修改 ADSP 风扇控速固件会直接改变主动散热策略。若将停转阈值、防抖时间
     设得过高，可能导致 SoC 温度升高、降频、异常重启、元件老化甚至硬件损坏。
   - 请保留保守的高温直通阈值（默认 CPU `>= 65.0°C` / GPU `>= 58.0°C` 立即
     跳过防抖全速响应），切勿仅依赖 SoC/DTS 的 `105°C` 临界保护兜底。
   - 本方案仅替换根分区与 `initrd` 中的 `qcadsp8280.mbn`，**不刷写 SPI NOR、
     不修改 BIOS、不改动熔丝密钥**。但若其他批次或 BIOS 版本启用了严格的
     ECDSA 签名校验，ADSP 会拒绝启动（通常表现为风扇恒转 100%、声卡与
     `radxa_svc_glink` 不可用），还原原厂文件重启即可恢复。

3. **已知固件/硬件禁忌（切勿触发）**
   - **切勿读取** `/sys/kernel/debug/radxa_svc_glink/tsens_all`（opcode `0x33`），
     这会导致 ADSP `charger_process` 直接崩溃（`EX:charger_process:0x3:radxa_svc_glink:0xb0:PC=0x6003`），
     导致 `hwmon` 风扇节点脱落直到重启。
   - **切勿在 ADSP 固件里访问 `PMC8280C GPIO_08`（`ppid=0x28f`）**：实测 PMIC
     Arbiter v5 权限表中 `GPIO_08`（`apid=433`）独占归属 `EE=0`（APPS/Linux），
     ADSP（`EE=3`）仅拥有 `LPG ch0..ch3`（`0x2e8..0x2eb`）。早期实验性 `GPIO_08`
     钩子曾导致开机卡死/复位，现已彻底移除并改为纯 ADSP 自有 `LPG ch3` 的
     `period_ns=27000`（9-bit）安全方案。由于 `qcom_q6v5_pas` 打包在 `initrd`
     内，若任何实验固件导致无法启动，可在内核启动参数临时追加
     `modprobe.blacklist=qcom_q6v5_pas` 进系统后执行 `restore.sh` 恢复。

4. **TrustZone 验签差异提醒**
   在作者实测的 Radxa Dragon Q8B（`V1.311`、BIOS `6.0.261015`）上，TrustZone
   会严格校验 `PH[1]` 中的 **SHA-384 段哈希表**，但放行非官方 ECDSA-P384
   签名与自签证书链。不同批次硬件或未来 BIOS 更新可能改变此行为。

5. **版权与合规说明**
   - 本仓库**不包含、不托管、不分发** `qcadsp8280.mbn` 或任何高通/瑞莎
     原厂闭源固件二进制文件。
   - 使用者需自行从合法拥有的设备（如本地 `radxa-firmware-sc8280xp` 包）
     获取原厂固件，并在本地使用本工具生成补丁镜像；由此涉及的保修失效或
     合规责任由使用者自行承担。

6. **一键回退与救砖**
   `tools/install.sh` 会自动在 `/var/backups/q8b-adsp-fanmod/` 下保存原厂
   `qcadsp8280.mbn.orig` 与 `initrd.img-<kver>.orig`，并生成 `restore.sh`。
   如遇异常，执行以下命令即可无损恢复：
   ```bash
   sudo /var/backups/q8b-adsp-fanmod/restore.sh
   sudo reboot
   ```
   - `apt` 升级 `radxa-firmware-sc8280xp` 会覆盖 `qcadsp8280.mbn`。升级后可运行
     `tools/q8b_fanmod.py verify` 检查，如需锁定版本可执行
     `sudo apt-mark hold radxa-firmware-sc8280xp`。
