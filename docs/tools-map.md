# hwbox 硬件 → 工具映射表

> 由 `python3 -m hwbox.toolsmap --write docs/tools-map.md` 从 `hwbox/tools.py` 生成，**别手改**；改工具清单请改 `tools.py`，表会跟着变。
>
> 版本 0.1.4 · 95 个外部工具 / 12 个分类

怎么读：

- **自带** = hwbox 自己读出来，不装任何东西；**外部工具** = 专业工具，hwbox 只负责「查装没装 / 给安装命令 / 能跑的直接跑」
- 风险：`只读` 随时可跑 · `加压` 会占满资源 · `改引导` 要重启 · `写固件` 不可逆 · `需编译` 要先 build
- `· root` = 这个工具本身要 root；`一键` = 界面里能直接点运行（参数固定、有硬超时），`—` 表示只给命令
- 安装列给的是 Debian / Ubuntu 的包名，Fedora、Arch、openSUSE 的差异名写在括号里；hwbox 运行时按本机包管理器自动换

## 一、总览

| 部件 | 页面（Web / TUI） | 自带检测 | 外部工具 | 可一键 | 需 root |
|---|---|---|---|---|---|
| **整机、系统与平台** | 综合测试 | 4 项 | 15 个 | 11 | 4 |
| **综合测试（整套基准与老化）** | 综合测试 | 2 项 | 4 个 | 1 | 0 |
| **处理器** | 处理器 | 4 项 | 17 个 | 12 | 2 |
| **内存** | 内存 | 4 项 | 8 个 | 5 | 2 |
| **磁盘与文件系统** | 磁盘 | 3 项 | 13 个 | 8 | 4 |
| **RAID 卡与 HBA** | 磁盘（只能到块设备层） | 1 项 | 3 个 | 2 | 3 |
| **显卡** | 显卡 | 3 项 | 31 个 | 11 | 6 |
| **网络** | 网络 | 1 项 | 4 个 | 2 | 0 |

合计 **95 个工具**，其中 52 个能一键运行、21 个需要 root、7 个要先编译、28 个没有发行版包（只能源码或官网）。

## 二、分部件详表

### 2.1 整机、系统与平台

页面：**综合测试**

hwbox 自带：

- 主机名、发行版、内核、架构、设备型号、主板、BIOS/固件版本与日期、序列号、运行时间、负载
- 健康评估：分区占用、温度、SMART、驱动缺失逐项给结论
- 全机温度告警：任何页面顶部，≥70°C 偏高、≥85°C 过高，联动到对应部件页
- 报告导出：纯文本 / 单文件 HTML / PDF（A4 分页）

自带的缺口：没有历史曲线（sar）、没有内核态剖析（perf / trace-cmd）、没有进程级 IO 归属（pidstat）；整机电源与 BMC 走 ipmitool

| 工具 | 干什么 | 风险 | 安装 | 一键 | 运行 |
|---|---|---|---|---|---|
| hardinfo | 系统信息汇总，硬件清单 / 内核模块 / PCI 设备；-r 可只出文本报告 | 只读 | `hardinfo`（dnf: hardinfo2 · pacman: hardinfo2） | 可 | `hardinfo -r -f text` |
| sar | 历史性能回看，需 sysstat 服务预先采集 | 只读 | `sysstat` | 可 | `sar -u 1 5` |
| vmstat | 内存换页、IO 等待、运行队列一屏看完，压测时最省事的观察窗 | 只读 | `procps` | 可 | `vmstat 1 5` |
| mpstat | 逐核 CPU 使用率与中断分布 | 只读 | `sysstat` | 可 | `mpstat -P ALL 1 3` |
| pidstat | 逐进程 CPU / IO / 内存 / 上下文切换 | 只读 | `sysstat` | 可 | `pidstat -d 1 3` |
| perf | 内核性能计数器剖析，CPU 侧定位热点的首选 | 加压 · root | `linux-tools-common`（dnf: kernel-tools · pacman: perf · zypper: perf） | 可 | `perf top` |
| PAPI | 硬件性能计数器统一接口，被大量剖析工具依赖 | 只读 | `papi-tools`（pacman: papi · zypper: papi） | 可 | `papi_avail` |
| trace-cmd | ftrace 的命令行前端，抓内核态延迟 | 加压 · root | `trace-cmd` | — | `trace-cmd record -p function sleep 5` |
| inxi | 一条命令汇总整机硬件与系统，输出紧凑，贴工单最方便 | 只读 | `inxi` | 可 | `inxi -Fxz` |
| lshw | PCI / USB / 内存 / 磁盘的设备树清单，验证“这块卡到底认没认”最快 | 只读 · root | `lshw` | 可 | `lshw -short` |
| htop | 最经典的进程 / CPU / 内存监视器，几乎每台机器都有 | 只读 | `htop` | — | `htop` |
| sensors | lm-sensors：CPU / 主板 / 显卡温度、风扇转速、电压，命令行一次看完 | 只读 | `lm-sensors` | 可 | `sensors` |
| btop | 彩色资源监视：CPU / 内存 / 磁盘 / 网络一屏（Process Explorer 的替代） | 只读 | `btop` | — | `btop` |
| ipmitool | 服务器带外管理：BMC 的温度、风扇、电压、电源与事件日志 | 只读 · root | `ipmitool` | 可 | `ipmitool sdr` |
| peak-mem | 统计一条命令跑完时的进程树峰值内存 | 需编译 | 源码编译 | — | `peak-mem -- ./build.sh` |

- `perf`：实际还要装 linux-tools-$(uname -r)
- `peak-mem`：cargo install peak-mem；只看内存不压测

### 2.2 综合测试（整套基准与老化）

页面：**综合测试**

hwbox 自带：

- 自带跑分：处理器单核 / 多核、内存带宽、磁盘顺序读写各出一份分
- 压力测试：CPU 满载 + 温度 / 频率曲线，跑完给结论

自带的缺口：没有成套的行业基准（UnixBench / Phoronix / Geekbench），也没有长时间老化（stress-ng / stressant）

| 工具 | 干什么 | 风险 | 安装 | 一键 | 运行 |
|---|---|---|---|---|---|
| UnixBench | 老牌综合 Unix 基准：CPU / 内存 / 进程 / 图形一次过一遍，单核多核各出一分 | 需编译 | 源码编译 | — | `./Run` |
| Phoronix Test Suite | 测试套件编排框架，内置 600+ 个基准，能出可比对的分数 | 加压 | `phoronix-test-suite` | — | `phoronix-test-suite benchmark pts/cpu` |
| stress-ng | 全维度压力：CPU / 内存 / IO / 调度器，一个工具覆盖所有部件 | 加压 | `stress-ng` | 可 | `stress-ng --cpu 8 --timeout 60s` |
| stressant | 老化测试：磁盘 / CPU / 网络一起压 | 加压 | `stressant` | — | `stressant --log-file stressant.log` |

- `UnixBench`：源码编译；已多年停更，结果只适合同机对比
- `Phoronix Test Suite`：Debian 只打包到 wheezy，新版要自己下
- `stressant`：Debian 源里时有时无，装不上属正常

### 2.3 处理器

页面：**处理器**

hwbox 自带：

- 多路（socket）拓扑：几颗 CPU、每颗几个物理核 / 几个线程
- 基准频率与当前频率、缓存层级（L1d / L1i / L2 / L3）
- 逐核使用率、指令集、占用最高的进程
- 单核 / 多核跑分（hwbox 自带简化版）

自带的缺口：不做长时间稳定性验证（sysbench / cpuburn），没有微架构计数器（perf / PAPI / lmbench），逐核频率曲线看 s-tui

| 工具 | 干什么 | 风险 | 安装 | 一键 | 运行 |
|---|---|---|---|---|---|
| CPU-X | CPU / 主板 / 内存信息面板，桌面版 AIDA64；--dump 可直接出文本报告 | 只读 | `cpu-x` | 可 | `cpu-x --dump` |
| lmbench | 微基准套件：系统调用开销、内存延迟与带宽、进程切换 | 加压 | `lmbench` | 可 | `lat_mem_rd 64m 128` |
| sysbench | CPU / 内存 / 线程 / 文件 IO 一把抓，最通用的压测工具 | 加压 | `sysbench` | 可 | `sysbench cpu --threads=8 run` |
| cpuburn | 汇编手写的纯烤机（burnP6 / burnK7 / burnMMX / burnBX 一套），专烧供电与散热 | 加压 | 官网 / 随驱动装 | 可 | `cpuburn -u 1` |
| cyclictest | 实时延迟抖动测量，看最坏情况延迟（实时业务必测） | 加压 · root | `rt-tests` | 可 | `cyclictest -m -Sp90 -i200 -h400 -D10m` |
| nbench | BYTEmark 整数 / 浮点 / 内存综合基准 | 加压 | `nbench` | 可 | `nbench` |
| i7z | 逐核频率、温度、C-state 实时查看 | 只读 · root | `i7z` | — | `i7z` |
| x86info | 老派 CPUID 信息读取 | 只读 | `x86info` | 可 | `x86info -a` |
| stress | 极简加压：平方根循环 + 可选内存 / IO 子进程，几十 KB，装完就能跑 | 加压 | `stress` | 可 | `stress --cpu 8 --io 4 --vm 2 --timeout 60s` |
| 7z | 7-Zip 自带跑分：压缩 / 解压循环，顺手把 CPU 和内存一起压（7z b） | 加压 | `p7zip-full` | 可 | `7z b` |
| ffmpeg | 真实负载烤机：x264 转码压满多核，比合成循环更接近实际工作 | 加压 | `ffmpeg` | 可 | `ffmpeg -f lavfi -i testsrc2=size=1280x720:rate=60 -t 20 -c:v libx264 -preset ultrafast -f null -` |
| HPL / Linpack | HPC 浮点算力标准（Linpack），服务器验收报告里常要这一项 | 需编译 | 源码编译 | — | `./xhpl` |
| Geekbench | 跨平台单核 / 多核跑分，方便和别的机器横向比（Geekbench 6） | 加压 | 官网 / 随驱动装 | — | `geekbench6` |
| cpuid | 直接读 CPUID：特性位、缓存、拓扑，比 x86info 新且准 | 只读 | `cpuid` | 可 | `cpuid` |
| s-tui | 终端里的频率 / 温度 / 占用曲线，压测时盯着看最直观 | 只读 | `s-tui` | — | `s-tui` |
| stockfish | 国际象棋引擎，自带 bench 当整数性能基准（Fritz Chess 的替代） | 加压 | `stockfish` | 可 | `stockfish bench` |
| y-cruncher | 算 π 与大数运算的烤机 + 跑分，超频圈常用（wPrime 的替代） | 加压 | 官网 / 随驱动装 | — | `./y-cruncher bench 100m` |

- `sysbench`：三种常用模式：cpu（质数）/ memory（带宽）/ fileio（磁盘），界面里跑的是 cpu，其余把命令复制出去改一下
- `cpuburn`：已随 hwbox 内置，开箱即用（默认烧满所有核，-u 1 每秒刷新）；Debian 源已移除，散热不良会真烧硬件
- `nbench`：近几版 Debian 已不带这个包，要用得找源码
- `i7z`：只认 Nehalem～Haswell 的老 Intel，新 CPU 上读数不准
- `x86info`：2008 年后基本停更，新平台会误报
- `7z`：老版本 Debian 包名 p7zip-full，新版本实际装的是 7zip；命令都是 7z b
- `HPL / Linpack`：要先装 BLAS（OpenBLAS / MKL）再编译，还要按内存写 HPL.dat；装了 NVIDIA HPC SDK 的话可直接跑 hpl.sh
- `Geekbench`：官网下 tar.gz 解压即用；结果要传到官网才看得到详细分项
- `y-cruncher`：官网下载解压即用；长时间跑发热很大，先看传感器页

### 2.4 内存

页面：**内存**

hwbox 自带：

- 总量、已用 / 可用 / 缓存 / 交换分区明细
- 全部插槽（含空槽）：每条容量、类型（DDR4/DDR5）、频率、厂商、型号、rank
- 逐条温度：有 SPD 传感器（DDR5 jc42 / spd5118）的插槽显示读数并按温度着色，没传感器的插槽保留一格显示「无传感器」
- 内存带宽实测（自带简化版）

自带的缺口：查不了物理错误（memtest86+ 需重启进 GRUB），不做加压（memtester / mprime / stressapptest），ECC 计数看 edac-util、SPD 原始时序看 decode-dimms

| 工具 | 干什么 | 风险 | 安装 | 一键 | 运行 |
|---|---|---|---|---|---|
| memtest86+ | 脱离操作系统跑的内存诊断，抓隐性位翻转最可靠 | 改引导 | `memtest86+` | — | `重启后在 GRUB 里选 memtest86+` |
| memtester | 用户态内存稳定性测试，可按容量指定 | 加压 · root | `memtester` | 可 | `memtester 8G 2` |
| mprime | Prime95 的 Linux 版，长时间烤机与稳定性验证 | 加压 | 官网 / 随驱动装 | — | `./mprime -t` |
| mbw | memcpy 型内存带宽，简单直接 | 加压 | `mbw` | 可 | `mbw -n 5 512` |
| STREAM | 内存带宽的事实标准，HPL 同源算法 | 需编译 | 源码编译 | — | `./stream` |
| stressapptest | 内存 + 缓存 + IO 混合压力，服务器验收常用（Google 出品） | 加压 | `stressapptest` | 可 | `stressapptest -s 60 -M 2048 -m 8` |
| edac-util | 读 EDAC，看 ECC 有没有记过错：可纠正 / 不可纠正各多少 | 只读 | `edac-utils` | 可 | `edac-util -v` |
| decode-dimms | 从 SPD EEPROM 读内存条原始信息：时序、rank、厂商、序列号 | 只读 · root | `i2c-tools` | 可 | `decode-dimms` |

- `mprime`：官方下载解压即用

### 2.5 磁盘与文件系统

页面：**磁盘**

hwbox 自带：

- 所有物理块设备、分区表、挂载点与占用
- SMART：温度、通电时间、启停次数、寿命消耗、重映射扇区、NVMe / SATA 属性明细、自检记录
- 顺序读写测速 + 4K 随机 IOPS（O_DIRECT，绕开页缓存）

自带的缺口：没有队列深度 / 混合读写矩阵（fio / iozone / bonnie++），坏道与扩容盘只能靠 badblocks / f3，目录占用看 ncdu

| 工具 | 干什么 | 风险 | 安装 | 一键 | 运行 |
|---|---|---|---|---|---|
| fio | 最主流的 IO 压测，能精确描述读写比例、块大小、队列深度 | 加压 | `fio` | 可 | `fio --name=t --rw=randread --bs=4k --iodepth=32 --size=1G --runtime=30` |
| iozone | 文件系统综合基准，覆盖读写 / 重写 / 随机 / 跨文件 | 加压 | `iozone3`（pacman: iozone · zypper: iozone） | 可 | `iozone -a -s 1g -r 4k` |
| bonnie++ | 吞吐与元数据操作（创建 / 删除 / stat）压力 | 加压 | `bonnie++` | 可 | `bonnie++ -d /tmp -s 2g` |
| tiobench | 多线程 IO 测试 | 加压 | `tiobench` | 可 | `tiotest -t 8 -f 8 -r 1000` |
| nvme-cli | NVMe 专用：控制器 / 命名空间清单、SMART 日志、固件版本 | 只读 | `nvme-cli` | 可 | `nvme list` |
| hdparm | SATA 盘的缓存与直读测速、APM / 待机设置 | 只读 · root | `hdparm` | — | `hdparm -tT /dev/sda` |
| ioping | 像 ping 一样测 IO 延迟，比吞吐更容易暴露卡顿 | 只读 | `ioping` | 可 | `ioping -c 10 .` |
| f3 | 验 U 盘 / SD 卡真实容量，抓扩容盘（MyDiskTest 的替代） | 只读 · root | `f3` | — | `f3probe --time-ops /dev/sdX` |
| badblocks | 整盘坏道扫描，读写校验比只看 SMART 更直接（HD Tune 的替代） | 加压 · root | `e2fsprogs` | — | `badblocks -svn /dev/sdX` |
| dd | 最快的顺序读写粗测：一条命令看这块盘大概多少 MB/s | 加压 | `coreutils` | — | `dd if=/dev/zero of=/tmp/hwbox-dd.bin bs=1M count=1024 oflag=direct` |
| iostat | 按盘看吞吐、IOPS、await 与利用率，判断瓶颈在盘还是在应用 | 只读 | `sysstat` | 可 | `iostat -x 1 5` |
| iotop | 按进程看谁在读写磁盘，定位「盘忙但不知道谁在忙」 | 只读 · root | `iotop` | 可 | `iotop -o -b -n 3 -d 1` |
| ncdu | 按目录统计占用，找“谁把盘吃满了”（WizTree 的替代） | 只读 | `ncdu` | — | `ncdu /` |

- `bonnie++`：普通用户直接跑；root 身份下要加 -u root
- `tiobench`：2003 年后停更，Debian 只到 wheezy，测 IO 用 fio 更靠谱
- `hdparm`：把 /dev/sda 换成实际盘；-tT 只读，不动数据
- `f3`：f3probe 非破坏性；f3write/f3read 要写满整盘，别对着有数据的盘跑
- `badblocks`：-n 是非破坏性读写测试；不加 -n 会清数据，务必换成空闲盘
- `dd`：不加 oflag=direct 测的是页缓存，数字会虚高；dd 只测顺序，4K 随机看 fio / ioping
- `iotop`：要 root 才能看到所有进程；-b 是批处理模式，界面里能直接滚动

### 2.6 RAID 卡与 HBA

页面：**磁盘（只能到块设备层）**

hwbox 自带：

- RAID 卡挂出来的逻辑盘会作为普通块设备列出，容量、SMART 能看

自带的缺口：看不到阵列级别、重建进度、缓存电池、固件版本 —— 这部分只能厂商工具（storcli / MegaCLI / sas3flash）

| 工具 | 干什么 | 风险 | 安装 | 一键 | 运行 |
|---|---|---|---|---|---|
| storcli | Broadcom / LSI RAID 卡管理，MegaCLI 的继任者 | 只读 · root | 官网 / 随驱动装 | 可 | `storcli64 /c0 show all` |
| sas3flash | SAS3 HBA 固件刷新与 NVDATA 更新 | 写固件 · root | 官网 / 随驱动装 | — | `sas3flash -list` |
| MegaCLI | 老版 LSI RAID 管理命令行 | 只读 · root | 官网 / 随驱动装 | 可 | `MegaCli64 -AdpAllInfo -aALL` |

- `sas3flash`：刷固件不可逆，务必先备份 NVDATA
- `MegaCLI`：已停止公开分发，功能被 storcli 完全覆盖

### 2.7 显卡

页面：**显卡**

hwbox 自带：

- 全部 PCI 显示适配器（独显 / 集显 / 服务器 BMC 显卡），不只第一块
- 逐卡：插槽、驱动与版本、显存、显存温度、核心温度、利用率（NVIDIA 走 nvidia-smi 对齐 PCI 地址，显存温度取 temperature.memory；AMD / Intel 取 hwmon 的 mem 标签）
- CUDA 版本、nvidia-smi 可见的多卡列表

自带的缺口：没有实时曲线（nvtop / amd-smi / intel_gpu_top）、没有数据中心级诊断（dcgmi / RVS）、没有图形基准（glmark2 / vkmark）、没有图形烤机（FurMark）；算力烤机用内嵌 gpustress

**显卡 · 驱动与计算平台**

| 工具 | 干什么 | 风险 | 安装 | 一键 | 运行 |
|---|---|---|---|---|---|
| NVIDIA 驱动 | 显卡驱动；nvidia-smi 看型号、驱动版本、温度、显存占用与运算进程 | 只读 | 官网 / 随驱动装 | 可 | `nvidia-smi` |
| CUDA Toolkit | CUDA 编译器与工具链；编译 CUDA 程序的前置条件 | 只读 | 官网 / 随驱动装 | 可 | `nvcc --version` |
| gpustress | CUDA 算力烤机（内嵌 Linux 版）：FP32/INT64/低精度全负载 + CPU 逐位校验，另有显存坏块、带宽填充、性能跑分模式 | 加压 | 官网 / 随驱动装 | 可 | `gpustress --mode stress -t 60` |

- `NVIDIA 驱动`：装驱动用「软件和更新→附加驱动」或官网 runfile；装完需重启
- `CUDA Toolkit`：发行版源里的版本较旧，建议按官网选版本；装后把 /usr/local/cuda/bin 加进 PATH
- `gpustress`：已随 hwbox 内置，无需另装 CUDA Toolkit，驱动就绪即可跑；完整模式/参数在「压力测试」页的 gpustress 面板

**显卡 · NVIDIA**

| 工具 | 干什么 | 风险 | 安装 | 一键 | 运行 |
|---|---|---|---|---|---|
| nvidia-settings | NVIDIA 官方设置面板，命令行 -q 可查时钟、风扇、显存分配 | 只读 | `nvidia-settings` | — | `nvidia-settings -q gpus` |
| nvtop | 多卡实时监控，TUI 里最顺手的那个 | 只读 | `nvtop` | — | `nvtop` |
| DCGM (dcgmi) | 数据中心 GPU 管理与诊断；dcgmi diag 做整卡硬件体检 | 加压 · root | `datacenter-gpu-manager` | 可 | `dcgmi diag -r 2` |
| dcgmproftester | 按指定利用率造负载，配合 dcgmi 做功耗与压力打点 | 加压 · root | `datacenter-gpu-manager` | — | `dcgmproftester12 --no-dcgm-validation -t 1001 -d 60` |
| cuda_memtest | 专门查显存软错 / 坏块：跑一遍比只看带宽更能说明显存本身有没有问题 | 加压 · root | 官网 / 随驱动装 | 可 | `cuda_memtest --disable_test 0 --num_passes 1 --num_iterations 100` |
| NCCL Tests | 多卡 / 多机通信带宽与正确性，AI 集群跑分必备 | 加压 | 官网 / 随驱动装 | — | `./all_reduce_perf -b 8 -e 8G -f 2 -g 8` |
| nvbandwidth | 显存、PCIe、NVLink P2P 带宽的官方测量工具 | 加压 | 官网 / 随驱动装 | 可 | `./nvbandwidth` |
| Nsight Compute (ncu) | 内核级性能剖析，逐 kernel 看瓶颈在算力还是访存 | 加压 | 官网 / 随驱动装 | — | `ncu --set full ./app` |
| Nsight Systems (nsys) | 系统级时间线追踪，看 CPU 与 GPU 的空转与同步 | 加压 | 官网 / 随驱动装 | — | `nsys profile -o out ./app` |
| cuda-bandwidthTest | CUDA 自带的显存带宽测试 | 需编译 | 源码编译 | — | `./bandwidthTest` |
| cuda-deviceQuery | 列出计算能力、显存、驱动版本等设备属性 | 需编译 | 源码编译 | — | `./deviceQuery` |
| NVIDIA HPC Benchmarks | HPL / HPL-MxP / STREAM 的容器化套件，Top500 口径 | 加压 | 官网 / 随驱动装 | — | `./hpl.sh --dat ./hpl-linux-x86_64/sample-dat/HPL-1GPU.dat` |
| FurMark | 极限拷机，专治散热与供电 | 加压 | 官网 / 随驱动装 | — | `furmark` |

- `DCGM (dcgmi)`：支持一键安装（自动配 NVIDIA CUDA 官方源并装 datacenter-gpu-manager-4-core）；默认源里没有；不装也能用内置 NVML 直采看温度/功耗/Replay
- `cuda_memtest`：要自己 make；多卡用 --device 指定。算力机验收建议 gpustress 之后再单独跑一遍
- `NCCL Tests`：源码编译
- `nvbandwidth`：源码编译，需 CMake
- `Nsight Compute (ncu)`：旧名 nv-nsight-cu-cli 已弃用
- `cuda-bandwidthTest`：cuda-samples 里自行编译
- `NVIDIA HPC Benchmarks`：容器镜像，需 NGC 账号
- `FurMark`：Linux 版停在 1.9.2（2011 年），新卡基本跑不起来

**显卡 · AMD**

| 工具 | 干什么 | 风险 | 安装 | 一键 | 运行 |
|---|---|---|---|---|---|
| rocminfo | ROCm 的 agent / 队列 / 显存拓扑，装完 ROCm 第一件事就是跑它 | 只读 | `rocminfo` | 可 | `rocminfo` |
| amd-smi | ROCm 官方 GPU 管理与监控，已取代 rocm-smi | 只读 | 官网 / 随驱动装 | 可 | `amd-smi monitor` |
| amdgpu_top | AMD 显卡实时监控 TUI，能看到各队列占用 | 需编译 | 源码编译 | — | `amdgpu_top` |
| radeontop | 老牌占用率与显存监控，轻量 | 只读 · root | `radeontop` | — | `radeontop` |
| RVS | ROCm Validation Suite，AMD 官方的验证与压测套件 | 加压 · root | 官网 / 随驱动装 | — | `rvs -c conf/gst_single.conf` |
| rocm-bandwidth-test | 显存与卡间 P2P 带宽测量 | 加压 | 官网 / 随驱动装 | 可 | `rocm-bandwidth-test` |

- `rocminfo`：Debian / Ubuntu 官方源有包；只是查询，不动显卡
- `amd-smi`：随 ROCm 安装
- `amdgpu_top`：cargo 安装或发行版社区源
- `RVS`：等同于「AMD 版 dcgmi diag」
- `rocm-bandwidth-test`：随 ROCm 安装

**显卡 · Intel**

| 工具 | 干什么 | 风险 | 安装 | 一键 | 运行 |
|---|---|---|---|---|---|
| intel_gpu_top | Intel 核显 / 独显的引擎占用与频率 | 只读 · root | `intel-gpu-tools` | — | `intel_gpu_top` |

**显卡 · 通用图形基准**

| 工具 | 干什么 | 风险 | 安装 | 一键 | 运行 |
|---|---|---|---|---|---|
| glmark2 | OpenGL 2.0 / ES 2.0 基准，看图形栈是否正常 | 加压 | `glmark2` | — | `glmark2 --fullscreen` |
| vkmark | Vulkan 基准，测驱动与渲染管线 | 加压 | `vkmark` | — | `vkmark` |
| glxgears | 最简单的 OpenGL 冒烟：开窗看帧率，只验证「驱动 / 渲染通不通」 | 只读 | `mesa-utils`（dnf: glx-utils · zypper: Mesa-demo-utils） | — | `glxgears` |
| GpuTest | 跨平台 OpenGL 压力测试（含 FurMark 同款皮毛场景），烤核心 + 显存 | 加压 | 官网 / 随驱动装 | — | `GpuTest` |
| Blender | 真实渲染负载：Cycles 跑一帧，CPU / GPU 渲染算力都能测 | 加压 | `blender` | — | `blender -b` |
| xmrig | 挖矿算法负载（RandomX / KawPow），纯拿来压 CPU 与 GPU 看稳定性 | 加压 | `xmrig` | 可 | `xmrig --bench=1M` |
| MangoHud | 游戏 / Vulkan 程序的叠加层：帧率、帧时间、GPU 温度频率压在画面上 | 只读 | `mangohud` | — | `mangohud glxgears` |
| glxinfo | 查 OpenGL 渲染器、直接渲染是否启用 | 只读 | `mesa-utils`（dnf: glx-utils · zypper: Mesa-demo-utils） | 可 | `glxinfo -B` |

- `glmark2`：需要 X 或 Wayland 会话
- `glxgears`：vsync 开着时帧率被锁在 60，别拿它当性能数字
- `GpuTest`：官网下压缩包解压即用，要图形界面；多卡可分别指定
- `Blender`：要有 .blend 场景才有意义；官方 Blender Benchmark 是另一个独立安装包
- `xmrig`：--bench 只跑本地基准、不连矿池；公司环境先确认合规再装

### 2.8 网络

页面：**网络**

hwbox 自带：

- 接口状态、协商速率、IPv4 / IPv6、MAC、收发字节

自带的缺口：不测实际吞吐（iperf3 / netperf），不做驱动级错误计数下钻（ethtool -S）

| 工具 | 干什么 | 风险 | 安装 | 一键 | 运行 |
|---|---|---|---|---|---|
| iperf3 | 点对点带宽，最常用的那个 | 加压 | `iperf3` | — | `iperf3 -s   # 对端 iperf3 -c <本机IP>` |
| netperf | TCP / UDP 吞吐与请求响应延迟 | 加压 | `netperf` | — | `netperf -H <对端> -t TCP_STREAM` |
| mtr | ping + traceroute 合体：逐跳看丢包和抖动，判断是链路还是对端 | 只读 | `mtr-tiny` | 可 | `mtr -rwc 10 8.8.8.8` |
| ethtool | 协商速率、驱动、丢包与错误计数 | 只读 | `ethtool` | 可 | `ethtool -S eth0` |

- `netperf`：已停更，脚本化批量测试仍好用
- `mtr`：把 8.8.8.8 换成对端地址；-r 出报告，-w 不截断列宽

## 三、hwbox 不管、或只做到一半的部件

| 部件 | hwbox 现状 | 现在该用什么 |
|---|---|---|
| 显示器 / 屏幕 | Web 版自带屏幕测试页 | 纯色找坏点、坏点网格、漏光、11 级灰阶、RGB 色带、文本清晰度，六种模式，不用外部工具 |
| AI 推理 / 大模型 | Web 版自带模型测试页（内置算力基准、模型压力测试 + vLLM / llama.cpp 探测与 token/s 实测） | 内置基准与压测跑的是 CPU 上的前向吞吐，不代表 GPU 算力或某个框架的真实性能；真实推理速度用 vLLM / llama-bench 实测 token/s；模型可用内置 hf-mirror 搜索与一键下载到 ~/models（断点续传） |
| 主板 / BIOS 固件 | 只读型号、版本、日期 | 刷写走厂商工具（fwupd / afuflash / 各家的 .bin），hwbox 不做写固件这类不可逆操作 |
| USB / 外设 | 未覆盖 | lsusb、usb-devices；需要抓包用 usbmon + Wireshark |
| 风扇 / 电源 / 电池 | 传感器页读 hwmon 的转速、电压、功耗 | 电池看 upower -i；服务器整机电源/风扇走 BMC（ipmitool，需 root） |
| TPM / 安全芯片 | 未覆盖 | tpm2-tools（tpm2_getcap、tpm2_pcrread） |
| IPMI / BMC 带外 | 未覆盖 | ipmitool（sdr / sensor / sel，需 root 与 /dev/ipmi0） |
| 超频 / 改电压 | 不做 | 工作机与服务器上这类操作风险不对等，hwbox 只管读和轻量压测 |

## 四、统计口径

| 指标 | 数值 | 说明 |
|---|---|---|
| 外部工具 | 95 | `tools.py` TOOLS 条目数 |
| 分类 | 12 | 处理器 / 内存 / 显卡（5 类）/ 磁盘 / RAID / 网络 / 综合基准 / 系统与追踪 |
| 可一键运行 | 52 | `gui_argv()` 有固定参数与超时 |
| 需 root | 21 | 多数是压测、固件、内核剖析 |
| 需编译 | 7 | 发行版没包的源码项目 |
| 无发行版包 | 28 | 只能官网下载或随驱动 / ROCm 装 |

