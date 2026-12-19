# q8b-adsp-fanmod

面向 **Radxa Dragon Q8B（Snapdragon 8cx Gen 3 / SC8280XP）** 的 **ADSP 原生风扇固件补丁工具**（`qcadsp8280.mbn`）——不跑任何 Linux 后台调速脚本，直接在 ADSP 副芯片原生 `radxa_fanctl` 里实现 **低温 0 转停转** 与 **5 秒 Hexagon V68 原生防抖**。

[English README](README.md) · [深入技术分析](docs/TECHNICAL_ANALYSIS.md) · [免责声明与恢复指南](docs/DISCLAIMER.md) · [开源协议 (LICENSE)](LICENSE)

> **警告**：修改 ADSP 风扇控速固件会改变主动散热行为，且依赖于本机 TrustZone 的验签策略。操作前请务必阅读 [docs/DISCLAIMER.md](docs/DISCLAIMER.md)。本仓库**不分发**任何原厂闭源 `.mbn` 固件，仅提供可复现的开源补丁脚本、汇编源码与校验清单，供用户在本地基于自有原厂固件生成补丁镜像。

## 核心改动

官方 `radxa-firmware-sc8280xp` `0.2.44` 默认 `performance` 档最低转速写死为 **37.5%（`pwm1=96`）**、`quiet` 档最低 **12.5%（`pwm1=32`）**，且监听全部 16 路单核传感器，后台任务偶发瞬时跳温超过 `42°C` CPU / `35°C` GPU 就会立刻拉起风扇。

1. **低温 0 转停转（仅改数据表）**：将 `quiet` 和 `performance` 的 `base_duty_ns` 均改为 `40000`（反相后即风扇 **0%**），其余起转/满速阈值、升降速斜率、传感器列表与故障保护全部保持原厂不变。
2. **ADSP 原生 5 秒防抖钩子（Hexagon V68，148 字节）**：仅挂钩 `AUTO` 自动模式下的 `0x60041234: call 0x600416c0` -> `0x60160800`：
   - 风扇停转时，需连续高于起转温度 **`5.0 秒`（`25 × 200 ms`）** 才允许起转，彻底过滤偶发短脉冲。
   - 一旦回落到起转阈值以下，防抖计数立即清零。
   - **高温直通保护**：`CPU >= 65.0°C` 或 `GPU >= 58.0°C`（有符号比较）立即跳过防抖，零延迟响应。
   - **已转不卡顿**：若风扇正在运转（`current_duty_ns < base_duty_ns`），跳过防抖，平滑走完原厂降速斜率。
   - 不影响 `MANUAL` 手动、`FULL_SPEED` 全速和传感器故障应急保护路径。
3. **重算段哈希**：扩展 `PH[15].filesz`（`0x1607a4 -> 0x160900`，仍在原有 `memsz=0x161000` 内）并更新 `PH[1]` 里 `PH[0]` 与 `PH[15]` 的 SHA-384 摘要（可选 `--self-sign` 生成自签测试证书链）。

## 快速使用

```bash
# 查看原厂固件参数并校验全部 26 个 ELF 段 SHA-384 哈希
python3 tools/q8b_fanmod.py inspect /lib/firmware/qcom/sc8280xp/radxa/dragon-q8b/qcadsp8280.mbn

# 运行单元测试与 Hexagon V68 指令级微仿真
python3 tools/test_q8b_fanmod.py

# 本地生成带防抖补丁的镜像（零外部依赖，无需安装 LLVM）
python3 tools/q8b_fanmod.py patch \
  -i /lib/firmware/qcom/sc8280xp/radxa/dragon-q8b/qcadsp8280.mbn \
  -o /tmp/qcadsp8280-patched.mbn \
  --debounce-sec 5.0 --bypass-cpu-c 65.0 --bypass-gpu-c 58.0

# 备份原厂文件、原子写入固件并更新 initrd（需重启生效）
sudo tools/install.sh
sudo reboot
```

常用参数：`--assemble`（调用 `llvm-mc-19` 从 `asm/debounce_hook.s` 重汇编并逐字节比对）、`--no-debounce`（仅改 0 转曲线，共改 52 字节）、`--default-profile quiet`（开机默认 `quiet` 档）。

## 一键回退

```bash
sudo /var/backups/q8b-adsp-fanmod/restore.sh
sudo reboot
```

## 验证状态

- 仅 0 转曲线版（`aebc424e...`）：**已冷启动实机验证通过**（待机 `pwm1=0`、`pwm_value=63`、`fault_count=0`，1 秒满载拉升至 `pwm1=31` 后平滑归零，声卡/CDSP/VPU/NVMe/网卡均正常）。
- 0 转曲线 + 5 秒原生防抖版（`c4267d82...`）：**已冷启动实机验证通过**（1.5 秒 8 核脉冲冲至 `53.7°C` 全程保持 `pwm1=0`；6 核持续负载在过线 **`5.03 秒`** 后准时起转拉升至 `pwm1=99` 并平滑归零；8 核突发冲过 `65.8°C` 后 **`0.15 秒`** 立即跳过防抖起转；`fault_count=0`、`0` 失败服务，声卡/CDSP/VPU/NVMe/`eth0` 均正常）。无 LLVM 环境直接生成镜像的 SHA-256 与 `--assemble` 逐字节一致。

## 开源协议

所有原创脚本、Hexagon 汇编源码、清单与文档采用 **MIT License**（见 [LICENSE](LICENSE)）。仓库不包含也不分发高通/瑞莎原厂 `.mbn` 固件。
