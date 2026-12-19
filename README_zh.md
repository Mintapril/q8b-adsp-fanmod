# q8b-adsp-fanmod

面向 **Radxa Dragon Q8B（Snapdragon 8cx Gen 3 / SC8280XP）** 的 **ADSP 原生风扇固件补丁工具**（`qcadsp8280.mbn`）——不跑任何 Linux 后台调速脚本，直接在 ADSP 副芯片原生 `radxa_fanctl` 里实现 **低温 0 转停转**、**5 秒 Hexagon V68 原生防抖** 和 **`37.57 kHz` 9-bit 根治待机抽动**。

[English README](README.md) · [深入技术分析](docs/TECHNICAL_ANALYSIS.md) · [免责声明与恢复指南](docs/DISCLAIMER.md) · [开源协议 (LICENSE)](LICENSE)

> **警告**：修改 ADSP 风扇控速固件会改变主动散热行为，且依赖于本机 TrustZone 的验签策略。操作前请务必阅读 [docs/DISCLAIMER.md](docs/DISCLAIMER.md)（含 `tsens_all` 崩溃提醒与 SPMI 通道归属警示）。本仓库**不分发**任何原厂闭源 `.mbn` 固件，仅提供可复现的开源补丁脚本、汇编源码与校验清单，供用户在本地基于自有原厂固件生成补丁镜像。

## 核心改动

官方 `radxa-firmware-sc8280xp` `0.2.44` 有三个问题：
- 默认 `performance` 档最低转速写死为 **37.5%（`pwm1=96`）**、`quiet` 档最低 **12.5%（`pwm1=32`）**；
- 监听全部 16 路单核传感器，后台偶发瞬时跳温超过 `42°C` CPU / `35°C` GPU 就会立刻起转；
- 原厂 `period_ns = 40000` 会让硬件 LPG 退化到 **6-bit（`max=63`）**，即使 `pwm1=0`（`pwm_value=63`）仍留有 **`1/64 = 1.562%`（`615.2 ns`）** 的低电平毛刺（反相成 `+5V` 脉冲），足以让风扇每隔几秒低速抽转约 3 秒。

本补丁通过纯 ADSP 原生方式同时解决这三点（**仅改 `254` 字节，不碰 `GPIO_08`**）：

1. **低温 0 转停转（仅改数据表）**：将 `quiet` 和 `performance` 的 `base_duty_ns` 均设为 `period_ns`（反相后即风扇 **0%**），其余起转/满速阈值、传感器列表与故障保护保持原厂不变。
2. **`37.57 kHz` 9-bit 根治待机抽动（`--period-ns 27000`，默认）**：将 `fanctl_cfg.period_ns` 从 `40000` 改为 `27000`（实际 `26615 ns / 37.57 kHz` 超声频段，自动切入 **9-bit `max=511`**），残余低脉宽从 `615.2 ns` 骤降至 **`52.0 ns / 0.195%`**（缩小 12 倍），并按比例缩放 `ramp_up_ns`/`ramp_down_ns` 保持原厂升降速时间常数。只使用 ADSP 自有的 `LPG ch3`（`0x2eb`），零新增汇编钩子。
3. **ADSP 原生 5 秒防抖钩子（Hexagon V68，148 字节）**：仅挂钩 `AUTO` 自动模式下的 `0x60041234: call 0x600416c0` -> `0x60160800`：
   - 风扇停转时，需连续高于起转温度 **`5.0 秒`（`25 × 200 ms`）** 才允许起转。
   - 一旦回落到起转阈值以下，防抖计数立即清零。
   - **高温直通保护**：`CPU >= 65.0°C` 或 `GPU >= 58.0°C`（有符号比较）立即跳过防抖，零延迟响应。
   - **已转不卡顿**：若风扇正在运转（`current_duty_ns < base_duty_ns`），跳过防抖，平滑走完原厂降速斜率。
   - 不影响 `MANUAL` 手动、`FULL_SPEED` 全速和传感器故障应急保护路径。
4. **重算段哈希**：扩展 `PH[15].filesz`（`0x1607a4 -> 0x160900`，仍在原有 `memsz=0x161000` 内）并更新 `PH[1]` 里 `PH[0]` 与 `PH[15]` 的 SHA-384 摘要（可选 `--self-sign` 生成自签测试证书链）。

## 快速使用

```bash
# 查看原厂固件参数、LPG 分辨率/毛刺预测并校验全部 26 个 ELF 段 SHA-384 哈希
python3 tools/q8b_fanmod.py inspect /lib/firmware/qcom/sc8280xp/radxa/dragon-q8b/qcadsp8280.mbn

# 运行单元测试、LPG 选择器测试与 Hexagon V68 指令级微仿真
python3 tools/test_q8b_fanmod.py

# 本地生成默认补丁镜像（27000ns 9-bit + 0 转 + 5 秒防抖，零外部依赖，无需 LLVM）
python3 tools/q8b_fanmod.py patch \
  -i /lib/firmware/qcom/sc8280xp/radxa/dragon-q8b/qcadsp8280.mbn \
  -o /tmp/qcadsp8280-patched.mbn

# 备份原厂文件、原子写入固件并更新 initrd（需重启生效）
sudo tools/install.sh
sudo reboot
```

常用参数：`--assemble`（调用 `llvm-mc-19` 从 `asm/debounce_hook.s` 重汇编并逐字节比对）、`--period-ns 40000`（保留原厂 6-bit 周期，可逐字节复现 `v1.0.0` 镜像）、`--no-debounce`（仅改曲线不含防抖钩子）、`--default-profile quiet`（开机默认 `quiet` 档）。

## 一键回退

```bash
sudo /var/backups/q8b-adsp-fanmod/restore.sh
sudo reboot
```

## 验证状态

- **默认 `v1.1.0` 版（`27000 ns` 9-bit + 0 转 + 5 秒防抖，`cde446ba...`，共改 254 字节）**：**已无黑名单冷启动实机验证通过**（待机 `pwm1=0`、`pwm_value=511`、`actual_period_ns=26615 / 37.57 kHz`、`eb41=07 eb42=00 eb44=ff eb45=01 eb46=80`、`fault_count=0`、`tx=rx=625`、`0` 失败服务；用户实机 A/B 确认待机完全不抽转且 19% 转速平滑无异响；1.5 秒小核脉冲及 `3s+1.8s+3s` 双脉冲全程 `pwm1=0`，8 秒持续负载 **`+5.08 秒`** 准时起转，6 核 `>=65°C` 突发 **`0.20 秒`** 立即直通，`FULL_SPEED`/`MANUAL`/`AUTO` 切换正常，声卡/CDSP/VPU/NVMe/`eth0` 均正常）。
- 历史 `--period-ns 40000` 版（`v1.0.0` `c4267d82...`、仅曲线 `aebc424e...`）：仍可逐字节复现且已冷启动验证。

## 开源协议

所有原创脚本、Hexagon 汇编源码、清单与文档采用 **MIT License**（见 [LICENSE](LICENSE)）。仓库不包含也不分发高通/瑞莎原厂 `.mbn` 固件。
