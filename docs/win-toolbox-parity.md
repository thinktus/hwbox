# 图吧工具箱 → Linux 对照与收录情况

对照对象：Windows「图吧工具箱」常用工具 30 项（按清单条目归并） · hwbox 0.1.0 · 2026-12-10

一句话结论：**你列的这些，Linux 侧基本都有对等物**。30 项里 16 项 hwbox 已经直接覆盖
（自带检测 7 项、已收录同一工具 9 项），7 项这次补进了工具清单（共 19 个新条目），
1 项只能做到一半（分区 / 恢复），6 项不建议收录——它们是文件搜索、调试、做启动盘
这类「不是硬件检测」的活。

## 一、总览

| 结论 | 项数 | 含义 |
|---|---|---|
| 已覆盖 | 7 | hwbox 自己就读得出来，或同一工具已收录 |
| 已收录 | 9 | 工具清单里本来就有，能看状态 / 能一键跑 |
| 本次新增 | 7 | 这次补进 `tools.py`，共 19 个工具 |
| 部分覆盖 | 1 | 只读层面能替，写操作（分区 / 恢复）不代做 |
| 不收录 | 6 | 与硬件检测无关，或本身不可替代 |

工具清单从 58 → **77 个**，可一键运行 27 → **38 个**。

## 二、逐项对照

### CPU（8 项）

| 图吧工具 | Linux 替代 | hwbox 现在 | 差异 / 说明 |
|---|---|---|---|
| CPU-Z | `lscpu` / `cpuid` / `hardinfo` | 处理器页自带型号、缓存、多路拓扑；`hardinfo` 已收录；`cpuid` 本次新增 | CPUID 特性位 hwbox 只列指令集，全量位图看 `cpuid` |
| LinX | `stress-ng` / `mprime` | 都已在清单，`stress-ng` 可一键跑 | LinX 是 Linpack 前端，Linux 侧真要对分数用 `HPL`/`xhpl` |
| Prime95 | `mprime` | 已收录（官网下载） | 同一个东西的 Linux 版 |
| wPrime | `y-cruncher` | 本次新增 | 官网下载，跑 π / 大数，超频圈常用；发热大 |
| Fritz Chess Benchmark | `stockfish` | 本次新增，可直接 `stockfish bench` | 整数性能基准，分数不能和 Fritz 直接比 |
| cpuburner | `stress-ng --cpu` | 已收录（`cpuburn` 也在，需源码） | `burnP6` 一类专烧供电，散热差的机器别跑 |
| Core Temp | `sensors` / `s-tui` | 传感器页自带 hwmon 读数；`s-tui` 本次新增 | 缺的是「曲线」，`s-tui` 补的就是这个 |
| ThrottleStop | `thermald` / `intel-undervolt` / `ryzenadj` | 不收录 | 改电压是写操作，服务上风险不对等；需要就手动用，先确认 BIOS 允许 |

### 内存（4 项）

| 图吧工具 | Linux 替代 | hwbox 现在 | 差异 / 说明 |
|---|---|---|---|
| MemTest / MemTestPro | `memtester` | 已收录，需 root，可一键跑 256M×1 轮 | 系统内测试，跑不满整机内存时意义有限 |
| MemTest86 | 独立引导镜像 | `memtest86+` 已收录 | Debian/Ubuntu 装包后 GRUB 里直接多一项，不必自己刻 U 盘 |
| TM5 (TestMem5) | `memtest86+` / `stress-ng --vm` | 已收录；本次新增 `stressapptest` | `--vm` 只压内存子系统，查位翻转还得靠 memtest86+ |
| Thaiphoon / ZenTimings | `decode-dimms` / `edac-util` | 两个都本次新增 | SPD 原始时序看 `decode-dimms`；ECC 计错看 `edac-util`（不是时序工具，别混） |

### 显卡（5 项）

| 图吧工具 | Linux 替代 | hwbox 现在 | 差异 / 说明 |
|---|---|---|---|
| GPU-Z | `nvidia-smi` / `radeontop` / `glxinfo` / `nvidia-settings` | 显卡页自带逐卡型号、驱动、显存、温度、利用率；前三个已收录，`nvidia-settings` 本次新增 | 多卡按 PCI 地址对齐，BMC 显卡也列出来 |
| FurMark | `gpustress` / `glmark2` | 都已收录（`FurMark` 本身也在，但 Linux 版停在 2011 年，新卡跑不动） | 烤卡用内嵌 `gpustress`，图形栈验证用 `glmark2` |
| GpuTest | 本身跨平台 | 不收录 | 要桌面会话 + 图形栈，服务器上用不上，已有 `glmark2` / `vkmark` |
| 一键烤显卡 / 显存 | `gpustress` / `rocminfo`（AMD） | `gpustress` 已内嵌，`rocminfo` 本次新增 | 显存专项可用 `gpustress --mode memtest/fill` / `nvbandwidth` |
| nvInspector | `nvidia-smi` / `nvidia-debugdump` | `nvidia-smi` 已收录 | `nvidia-debugdump` 随驱动，出问题才抓 dump，不单列成条目 |

### 磁盘 / SSD（6 项）

| 图吧工具 | Linux 替代 | hwbox 现在 | 差异 / 说明 |
|---|---|---|---|
| AS SSD / CrystalDiskMark / ATTO / TxBench | `fio` / `dd` / `hdparm` / `ioping` | `fio` 已收录；`hdparm`、`ioping` 本次新增；`dd` 不收录 | hwbox 磁盘页自带顺序读写 + 4K 随机（O_DIRECT）；`dd` 谁都会，不占清单 |
| CrystalDiskInfo | `smartctl` | 磁盘页直接解析 SMART（温度、通电时间、寿命、重映射、自检记录） | 底层就是 smartctl，界面已给结论，不需要再装一个"查看器" |
| HD Tune | `badblocks` | 本次新增 | `-n` 非破坏性；不加 `-n` 会清数据 |
| DiskGenius | `gparted` / `parted` / `testdisk` | 部分覆盖：分区表和挂载只读展示 | 分区、恢复都是写操作，界面不代做；`testdisk` 交互式，自己终端里跑 |
| MyDiskTest | `f3`（`f3probe` / `f3write` / `f3read`） | 本次新增 | `f3probe` 非破坏性，验扩容盘；`f3write/f3read` 要写满整盘 |
| WizTree / SpaceSniffer | `ncdu` / `du` | `ncdu` 本次新增 | `du` 系统自带；`ncdu` 是 TUI，按目录下钻 |

### 硬件综合信息（1 组）

| 图吧工具 | Linux 替代 | hwbox 现在 | 差异 / 说明 |
|---|---|---|---|
| AIDA64 / HWiNFO / Speccy / HWMonitor | `hardinfo` / `inxi` / `lshw` / `sensors` | 概览页 + 传感器页自带；`hardinfo` 已收录；`inxi`、`lshw` 本次新增 | `inxi -Fxz` 适合贴工单，`lshw -short` 适合查"这块卡认没认" |
| RWEverything | `lspci` / `setpci` / `dmidecode` | 自带（dmidecode 读 DMI，lspci 读设备） | 直接读写 PCI 配置空间属危险操作，不收录 |

### 其他（5 项）

| 图吧工具 | Linux 替代 | hwbox 现在 | 差异 / 说明 |
|---|---|---|---|
| Rufus / UltraISO | `dd` / `xorriso` / Ventoy | 不收录 | 做启动盘不是检测；`mkisofs` 已被 `xorriso` 取代 |
| Ventoy2Disk | Ventoy 自带 Linux 脚本 | 不收录 | 同上 |
| Everything | `plocate` / `fd-find` | 不收录 | 文件搜索，与硬件无关（`mlocate` 已被 `plocate` 取代） |
| WinDbg | `gdb` / `coredumpctl` | 不收录 | 调试器，不属于硬件工具箱 |
| Process Explorer | `htop` / `btop` / `ps` / `pstree` | `btop` 本次新增 | `htop`、`ps` 系统自带；`btop` 一屏看 CPU/内存/磁盘/网络 |

## 三、这次新收录的 19 个工具

| 工具 | 分类 | 包名（Debian/Ubuntu） | 一键 | root |
|---|---|---|---|---|
| `cpuid` | 处理器 | `cpuid` | ✓ | |
| `s-tui` | 处理器 | `s-tui` | — | |
| `stockfish` | 处理器 | `stockfish` | ✓ | |
| `y-cruncher` | 处理器 | 官网下载 | — | |
| `stressapptest` | 内存 | `stressapptest` | ✓ | |
| `edac-util` | 内存 | `edac-utils` | ✓ | |
| `decode-dimms` | 内存 | `i2c-tools` | ✓ | ✓ |
| `nvidia-settings` | 显卡 · NVIDIA | `nvidia-settings` | — | |
| `rocminfo` | 显卡 · AMD | `rocminfo` | ✓ | |
| `nvme-cli` | 磁盘 | `nvme-cli` | ✓ | |
| `hdparm` | 磁盘 | `hdparm` | — | ✓ |
| `ioping` | 磁盘 | `ioping` | ✓ | |
| `f3` | 磁盘 | `f3` | — | ✓ |
| `badblocks` | 磁盘 | `e2fsprogs` | — | ✓ |
| `ncdu` | 磁盘 | `ncdu` | — | |
| `inxi` | 系统 | `inxi` | ✓ | |
| `lshw` | 系统 | `lshw` | ✓ | ✓ |
| `btop` | 系统 | `btop` | — | |
| `ipmitool` | 系统 | `ipmitool` | ✓ | ✓ |

「一键 = —」不是不能跑，是参数必须人来定（要指定盘、要交互、或要图形会话），
界面只给命令。要跑这些，复制命令到终端即可。

## 四、清单里可以修正的 7 处

1. `spdread` 不是通用工具 —— 读 SPD 用 `decode-dimms`（`i2c-tools` 包），或者
   `i2cdetect -y 0` 自己看地址。
2. `mkisofs` 已被 `xorriso` 取代，新系统上装不到 `mkisofs`。
3. `mlocate` 在 Ubuntu 20.04+/Debian 10+ 默认是 `plocate`。
4. `memtest86+` 是包，不需要自己刻盘：`apt install memtest86+` 之后 GRUB 菜单会多一项；
   要独立的 U 盘镜像再下 ISO。
5. `stress-ng --vm` 压的是内存分配与换页，**查不出位翻转**；物理错误只能靠 memtest86+。
6. `hdparm -tT` 只测顺序（还带缓存），4K 随机延迟看 `fio` 或 `ioping`。
7. LinX / wPrime / Fritz 的分数和 Linux 侧（`mprime` / `y-cruncher` / `stockfish`）
   **不可比**，只能同机前后对比。

## 五、装之前要知道的三件事

- **包名跨发行版会变**：`i2c-tools`、`nvme-cli`、`stressapptest` 各家基本同名，
  但 `hardinfo` → `hardinfo2`（Fedora/Arch）、`iozone3` → `iozone`、`mesa-utils` → `glx-utils`。
  hwbox 运行时按本机包管理器自动换，见 `tools.py` 的 `PKG_ALIAS`。
- **要 root 的 19 个**：多数是压测、固件、内核剖析、RAID、BMC。普通用户点「运行」会弹一次
  授权框（`pkexec`），或在终端里 `sudo` 跑。
- **破坏性操作不代跑**：`badblocks` 不加 `-n`、`f3write`、`sas3flash`、`blkdiscard` 这类，
  界面只给命令，风险写在同一行。

---

相关文档：[`tools-map.md`](tools-map.md)（部件 → 页面 → 自带检测 → 工具全表，自动生成）。
