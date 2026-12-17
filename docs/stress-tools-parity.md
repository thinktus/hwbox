# 压测 / 跑分清单核对（CPU · 内存 · 磁盘 · 显卡 · 监控 · 套件 · 网络）

> 对照对象：你给的「Linux 压测 / 跑分工具完整清单」，按条目归并后 54 条、去重 48 个工具
> 对照版本：hwbox 0.1.0 · 2026-12-10 · 工具清单 95 个 / 11 类
> 逐条结论：**原本就有 30 个**、**本次新增 18 个**、**不收录 6 条**（商业软件 / 没有固定命令 / 已有等价物）；
> 另有 4 条是同一二进制换命令（sysbench 的 memory / fileio、stress-ng 的 --vm、fio 的长时随机写）

一句话结论：**这份清单里的工具，Linux 侧没有一个是「找不到替代」的**；真正需要单独装的只有
Geekbench、HPL、cuda_memtest、GpuTest 这几个要官网下载或自己编译的，其余绝大多数
`apt install` 一行就够。本次把缺的 18 个补进 hwbox 清单后，工具总数 77 → **95**，
能一键运行的 38 → **48**，需要 root 的 19 → **21**。

怎么在 hwbox 里看到它们：工具跟着部件走 —— 终端 `hwbox` 进「处理器 / 内存 / 磁盘 /
显卡 / 网络」各页，页尾就是该部件的工具（按 `t` 直接装 / 跑）；整套基准与系统级剖析在
「综合测试」页。`hwbox --map` 另给「部件 → 工具」对照表。网页版 `hwbox --serve` 打开后
在对应页末尾就是这张卡片，每行都有 `复制 / 安装 / 运行 / 官网`，键盘 `↑↓ + Enter / i / r`
也能操作。

---

## 一、CPU（11 项）

| 清单项 | hwbox 里的名字 | 状态 | 说明 |
|---|---|---|---|
| stress-ng | `stress-ng` | 已在 | 界面里跑的是 `--cpu 0`（全核）+ 30s，另给 `--vm` / `--hdd` / `--matrix` 的组合 |
| stress | `stress` | **本次新增** | 极简版，几十 KB；界面里跑 `--cpu {cpus} --vm 2 --vm-bytes 512M --timeout 30s` |
| sysbench cpu | `sysbench` | 已在 | 界面跑 `cpu`；`memory` / `fileio` 是同一个二进制的另外两种模式，命令框里给 |
| mprime (Prime95) | `mprime` | 已在 | 需官网下压缩包；跑 `stress.txt` 才是长时间烤机 |
| HPL / Linpack | `HPL / Linpack` | **本次新增** | 要 BLAS + `HPL.dat`，界面不代跑（需编译）；装了 NVIDIA HPC SDK 可直接用 `hpl.sh` |
| 7z b | `7z` | **本次新增** | 装 `p7zip-full`（24.04 起实际装的是 `7zip`，命令仍是 `7z b`）；界面可一键跑 |
| x264 / ffmpeg | `ffmpeg` | **本次新增** | 界面跑 `testsrc2 → libx264 -preset ultrafast -t 20`，20 秒真实编码负载 |
| gcc 并行编译 | — | **不收录** | 没有固定命令，编译时间取决于项目；要模拟真实负载用 ffmpeg / 7z 更可比 |
| UnixBench | `UnixBench` | 已在 | 要 `make` 再跑，标「需编译」 |
| Geekbench | `Geekbench` | **本次新增** | 官网下 tar.gz；结果要上传官网才看得到分项，界面不代跑 |
| cbench | — | **不收录** | 极小众，且与 sysbench / 7z 的能力重叠 |

## 二、内存（7 项）

| 清单项 | hwbox 里的名字 | 状态 | 说明 |
|---|---|---|---|
| memtester | `memtester` | 已在 | 界面跑 256M×1 轮（短测）；长测按可用内存 70~80% 给，**别写 64G 直接跑**，会连系统一起 OOM |
| Memtest86+ | `memtest86+` | 已在 | 标「改引导」：**装包后 GRUB 菜单直接多一项**，不用非做 U 盘；要脱离 Linux 查隐性坏块 |
| stress-ng --vm | `stress-ng` | 已在（同一二进制） | 命令：`stress-ng --vm 8 --vm-bytes 16G --timeout 3600`；它压的是分配/换页，**查不出位翻转** |
| sysbench memory | `sysbench` | 已在（同一二进制） | 命令：`sysbench memory run`；看带宽与延迟 |
| STREAM | `STREAM` | 已在 | 标「需编译」；hwbox 跑分页有简化版带宽实测做对照 |
| mbw | `mbw` | 已在 | 界面可一键跑 `mbw -n 3 256` |
| mprime（混测） | `mprime` | 已在 | 大质数同时压内存控制器与缓存 |

顺带：ECC 机器的可纠正/不可纠正计数用 `edac-util`（已在清单），插槽与 SPD 原始时序用
`decode-dimms`（已在清单），这两项比 GUI 里的任何内存测试都更能说明「内存有没有真报错」。

## 三、硬盘 / NVMe / SSD（8 项）

| 清单项 | hwbox 里的名字 | 状态 | 说明 |
|---|---|---|---|
| fio | `fio` | 已在 | 界面跑 1M 顺序读 + `--direct=1`；4K 随机、队列深度、混合读写把命令复制出去改 |
| IOzone | `iozone` | 已在 | `-a -s 64m -r 4k`，文件系统层面宽范围 |
| Bonnie++ | `bonnie++` | 已在 | 界面对 root/普通用户自动加/不加 `-u root` |
| sysbench fileio | `sysbench` | 已在（同一二进制） | 命令：`sysbench fileio --file-total-size=4G prepare` → `run` → `cleanup` |
| hdparm | `hdparm` | 已在 | `-tT` 只测顺序读**且带缓存**，界面不代跑（要指定盘） |
| dd | `dd` | **本次新增** | 命令里已带 `oflag=direct`；界面不代跑（要指定盘和大小）。**不加 direct 测的是页缓存，数字虚高** |
| fio 长时随机写（老化） | `fio` | 已在（同一二进制） | 命令：`fio --name=老化 --rw=randwrite --bs=4k --iodepth=32 --runtime=3600 --time=1` |
| 另：NVMe 专用 | `nvme-cli` | 已在 | `nvme smart-log` / `nvme list`，看固件、温度、磨损 |

## 四、显卡（14 项）

| 清单项 | hwbox 里的名字 | 状态 | 说明 |
|---|---|---|---|
| gpu-burn | `gpustress`（内嵌，已替代 gpu-burn） | 已调整 | 界面跑 `gpustress --mode stress -t 60`；多卡自动遍历，长时间老化把秒数加大 |
| cuda_memtest | `cuda_memtest` | **本次新增** | 要 `make`，需 root；专门查显存软错/坏块，建议 gpustress 之后再单独跑 |
| DCGM (dcgmi diag) | `DCGM (dcgmi)` + `dcgmproftester` | 已在 | 数据中心卡首选；消费卡部分用例不支持，属正常 |
| nvbandwidth | `nvbandwidth` | 已在 | 卡间 NVLink / PCIe 带宽，正对你之前查 PCIe ×8 的场景 |
| xmrig | `xmrig` | **本次新增** | 界面跑 `--bench=1M`（本地基准，不连矿池）；**公司环境先确认合规** |
| glmark2 | `glmark2` | 已在 | 界面不代跑（会全屏渲染，要显示器） |
| vkmark | `vkmark` | 已在 | 同上 |
| glxgears | `glxgears` | **本次新增** | 只作冒烟；vsync 开着会锁 60 帧，别当性能数字 |
| Unigine (Heaven/Superposition) | — | **不收录** | 商业软件、体积大、要桌面会话；要 3D 烤机用 GpuTest |
| GpuTest / FurMark | `GpuTest` + `FurMark` | **本次新增 GpuTest** / FurMark 已在 | FurMark Linux 版有单独条目；两者都要图形界面 |
| Basemark GPU | — | **不收录** | 商业基准，Linux 支持有限 |
| Blender Benchmark | `Blender` | **本次新增** | 装 `blender` 包可跑 Cycles；官方 Blender Benchmark 是另一个独立安装包 |
| intel-gpu-tools | `intel_gpu_top` | 已在 | Intel 核显/独显的占用、频率、功耗 |
| 另：AMD | `rocm-bandwidth-test` / `RVS` / `amd-smi` | 已在 | ROCm 侧的带宽、稳定性、状态 |

## 五、监控（7 项）

| 清单项 | hwbox 里的名字 | 状态 | 说明 |
|---|---|---|---|
| htop / top | `htop` | **本次新增** | top 是 procps 自带，htop 是独立包；两者都是常驻 TUI，界面不代跑 |
| watch -n1 nvidia-smi | `NVIDIA 驱动`（nvidia-smi） | 已在 | 不用 watch：hwbox 压测窗口自带每秒刷新的 GPU 利用率/温度；命令版 `nvidia-smi -l 1` |
| nvtop | `nvtop` | 已在 | 终端里的类 htop GPU 监控 |
| sensors | `sensors` | **本次新增** | 装 `lm-sensors`；hwbox 传感器页直接读 hwmon，不装也能看 |
| iotop / iostat | `iotop` + `iostat` | **本次新增** | iotop 要 root（`-b` 批处理模式界面能滚）；iostat 在 sysstat 里 |
| vmstat | `vmstat` | **本次新增** | 换页 / IO 等待 / 运行队列，25 秒一屏 |
| MangoHud | `MangoHud` | **本次新增** | 叠加层，要挂在游戏 / Vulkan 程序上；压测看数用 hwbox 自带的指标条更省事 |

## 六、综合一键套件（4 项）

| 清单项 | hwbox 里的名字 | 状态 | 说明 |
|---|---|---|---|
| Phoronix Test Suite | `Phoronix Test Suite` | 已在 | 会联网下测试套件、耗时不可控，界面不代跑 |
| s-tui | `s-tui` | 已在 | 后台调 stress-ng + 温度/频率曲线，终端里跑 |
| HardInfo | `hardinfo` | 已在 | 图形化信息 + 内置基准 |
| OCCT (Linux) | — | **不收录** | 商业软件的 alpha 版，稳定性与授权都不适合塞进工具包 |

## 七、网络（3 项）

| 清单项 | hwbox 里的名字 | 状态 | 说明 |
|---|---|---|---|
| iperf3 | `iperf3` | 已在 | 界面只给命令（要填对端地址） |
| ntttcp | — | **不收录** | Linux 版少维护，能力被 iperf3 覆盖 |
| ping / mtr | `mtr` | **本次新增 mtr** | ping 是 iputils 自带；mtr 逐跳看丢包，界面跑 `-rwc 10 8.8.8.8`（地址自己换） |

另有 `netperf`、`ethtool` 也在清单里，`ethtool -i` 界面可直接跑。

---

## 你给的验收顺序，在 hwbox 里怎么走

| 步骤 | 原方案 | hwbox 里 |
|---|---|---|
| 1 | memtester 测系统内存 | 工具页搜 `memtester` → 运行（短测）；要长测把命令复制出去改大小 |
| 2 | stress-ng 双烤 CPU+内存 | 工具页 `stress-ng` 一键跑全核；内存侧再跑 `stress-ng --vm` 或 `stressapptest` |
| 3 | fio 测 NVMe | 工具页 `fio` 一键跑 1M 顺序 + direct；4K 随机用「磁盘」页自带的 4K 随机测速（O_DIRECT，数字不作假） |
| 4 | gpustress 烤全部 N 卡，全程挂 nvidia-smi / sensors / htop | 一键跑 `gpustress --mode stress -t 60`（显卡页与压力测试页均可），**执行窗口里的实时条就是 nvidia-smi + sensors 的合并版**（利用率 / 温度 / 功耗 / 每核）；要全量就开 `nvtop`、`sensors` |
| 5 | cuda_memtest 单独校验显存 | 工具页 `cuda_memtest`（需 root，装好后可一键跑） |

全程不用另开窗口：点「运行」后右下角浮出的执行窗口里，CPU 占用（含每核竖条）、频率、
温度、最热点、内存、GPU 利用率与温度每秒刷新，日志同步滚。

---

## 这份清单里可以修正的 8 处

1. **memtester 64G 10**：64G 机器上这么跑会先把系统压进 OOM；按可用内存 70~80% 给，且分多次跑。
2. **Memtest86+ 必须 U 盘**：装 `memtest86+` 包后 GRUB 里直接多一项，重启选它即可，不必刻 U 盘。
3. **stress-ng --vm 能查坏块**：不能。它只压分配与换页，位翻转要 memtest86+ 或 memtester。
4. **hdparm -t 看盘快慢**：只测顺序读、还受页缓存影响；4K 随机与真实 IOPS 用 fio。
5. **dd 测速**：不加 `oflag=direct` 测的是内存到内存，数字能差好几倍。
6. **sysbench cpu 默认单线程**：不加 `--threads=N` 只跑一个核，多核机器上会误判「CPU 很弱」。
7. **7z b / Geekbench 分数横向比**：受频率、温度墙、governor 影响很大；本机 32 核都在 `powersave`，
   压测前先 `cpupower frequency-set -g performance`，否则分数偏低且不稳定。
8. **fio 直接对裸盘写**：`--filename=/dev/nvme0n1` 会毁数据；用文件或确认是空盘再加 `--allow-...` 级别的参数。

另外两条实践建议：`gpustress` 随包内置，驱动就绪即可运行，`cuda_memtest` 需 root（要锁显存、读 ECC），
在 hwbox 里点运行会弹一次密码框；`xmrig` 只跑 `--bench`、不连矿池，但很多公司对「挖矿程序」
零容忍，装之前先确认合规。
