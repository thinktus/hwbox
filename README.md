# hwbox — Linux 硬件检测工具箱

一台服务器交到手上，想快速知道它是什么配置、盘还能不能用、温度正常不正常、性能够不够——
把零散在 `/proc`、`/sys`、`smartctl`、`lspci` 里的信息集中成一份能直接看的结论。

两种界面，同一套采集层：

| 命令 | 界面 | 适合 |
|---|---|---|
| `hwbox` | 终端界面 | SSH 登录后直接跑，不占端口、不开浏览器 |
| `hwbox --gui` / `hwbox-gui` | 图形界面，独立窗口 | 本地桌面用，图表、进度条、一键跑工具都在这儿 |
| `hwbox --serve` | 网页服务 | 装在服务器上，局域网里用浏览器直接打开（本机 IP + 端口） |

**不依赖机器上装没装 Python**：deb / tar.gz 里自带一份裁剪过的 CPython 3.12
（`/usr/lib/hwbox/runtime`，解压约 37MB），启动器优先用它，其次才用系统 `python3`。
代码只用标准库，不装任何第三方包。

## 安装

```sh
sudo dpkg -i hwbox_0.1.4_amd64.deb     # 9MB 左右，装完约 40MB（含自带解释器）
```

装完在应用菜单里会出现两个条目：**hwbox**（终端版）和 **hwbox GUI**（图形版）。
命令行同样可用 `hwbox` 和 `hwbox-gui`。

图形版会开一个**独立窗口**（没有地址栏和标签页），三级回退：

1. **Chromium 内核的 `--app` 窗口** —— 机器上有 Chrome / Edge / Chromium / Brave 就用这个。
   剪贴板、下载、缩放都是浏览器自己的成熟实现，最不容易出怪毛病。
2. **GTK + WebKit2** —— 更原生，但 WebKitGTK 在软件渲染的机器（虚拟机、无 GPU 加速的桌面）上，
   窗口放大后 viewport 不跟着变：右侧和下方留白，点那儿也没反应。所以放在第二档。
   需要系统 `python3-gi` + `gir1.2-webkit2-4.1`（deb 里是 Suggests：不装不会
   连带把整个 python3 拖下来，缺了自动走下一档）。
   自带解释器里没有这两个（PyGObject 是按系统解释器的 ABI 编的），没有就自动跳到下一档。
3. **默认浏览器标签页** —— 最差，但一定能开。

三种情况启动时都会打印用了哪一种。想强制指定就加 `--window`：

```sh
hwbox --gui --window chrome    # 只用 Chromium --app 窗口
hwbox --gui --window gtk       # 只用 GTK + WebKit
hwbox --gui --window browser   # 只在浏览器标签里开
```

免安装版：

```sh
tar xzf hwbox-0.1.4.tar.gz && cd hwbox-0.1.4
PREFIX=~/.local ./install.sh     # 装到用户目录，不要 sudo
```

## 读得到什么

- **整机**：主机名、系统、内核、架构、设备型号、主板、BIOS、运行时间、负载
- **概览**：标题旁直接标出整机品牌与型号（DMI 里是占位符的组装机改用主板型号）；
  下方 6 个实时数字（占用 / 温度 / 频率 / 内存 / 负载 / 显卡）每秒刷新，只读、不打扰
- **处理器**：多路（socket）拓扑，整机与每颗 CPU 的核心/线程/频率、缓存层级、指令集、占用最高的进程；
  逐核区一个物理核一个圈——外环负载、内环温度，核号与温度写在圈下，24 核两行看完，
  按线程的细节收在折叠里
- **内存**：总量与占用明细、交换分区、全部插槽（含空槽）与每条内存的容量/类型/频率/厂商/型号/rank、带宽实测；有 SPD 传感器的内存条（DDR5 的 jc42 / spd5118）逐条显示温度，没传感器的插槽也保留一格写「无传感器」
- **磁盘**：所有物理块设备枚举、分区表、挂载点与占用、SMART 健康（温度、通电时间、启停次数、寿命消耗、
  重映射扇区、NVMe 与 SATA 属性明细）、自检记录、顺序与 4K 随机读写测速
- **显卡**：所有 PCI 显示适配器（独显/集显/服务器 BMC 显卡），多卡逐块显示插槽、驱动、显存、显存温度（NVIDIA 走 nvidia-smi 的 temperature.memory，AMD/Intel 走 hwmon 的 mem 标签）、核心温度、利用率；没有显存温度传感器的卡如实写「无传感器」
- **传感器**：hwmon 的温度、风扇、电压、功耗
- **温度告警**：任何页面顶栏下都会检查全机温度——≥70°C 出现黄色「温度偏高」，≥85°C 变红色「高温告警」并给出最热部件和跳转链接；点 × 仅收到「比当前再高 2°C」才提醒，降回正常后自动消失。所有温度数字都按同一口径上色（正常 / 偏高 / 过高）
- **每秒刷新**：概览、处理器、内存、磁盘、显卡、传感器、网络七页的实时数字都按 1 秒自动刷新。
  只重画会变的那几块（数字、环、占用条、盘温、网口速率），不整页重排，滚动位置和按钮状态不受影响；
  整页重排才拿得到的（SMART 属性、内存条明细）留给「刷新 / 重新扫描」按钮
- **高对比主题**：5 套主题全部按高对比重做（纯黑底 + 亮白字，或纯白底 + 近黑字），
  字号上调，弱文字也保证可读；顶栏色点切换并记住选择
- **网络**：接口状态、速率、IPv4/IPv6、MAC、收发字节
- **跑分**：处理器单核/多核、内存带宽、磁盘顺序读写，加权成总分与等级
- **模型测试**（独立一页，排在「屏幕测试」和「综合测试」之间）：
  ①*推理算力* —— 纯 Python 手写的小神经网络前向，不依赖 numpy / torch，随包的解释器就能跑，
  测单核与多核样本吞吐、单样本延迟，折算 GFLOPS，并按同一套 1000 分口径评级。
  参考值（480 / 4500 样本/秒）按自带 CPython 3.12 定；同一台机器用系统 3.13 跑会高 4% 左右，
  所以换了解释器的分数别直接混比——页面上会标出当前用的是哪一份；
  ②*模型压力测试* —— 和短基准同一份网络负载，开满进程持续跑 15 秒～3 分钟，逐秒采样吞吐、温度与占用，
  给出平均/峰值吞吐、末段保持率、最高温度与稳定/过热/降频判定，看长时间满载扛不扛得住；
  ③*本地大模型* —— 探测 vLLM / llama.cpp / Python 推理库：vLLM 可复用已在跑的服务，
  也可临时起一个 `vllm serve`（测完自动关）打 OpenAI 接口算 token/s；llama.cpp 用 `llama-bench` 测 tg128；
  模型框能从候选里点选、也可手填路径，没装的给安装命令（`pip install vllm` 装到系统 python 即可：
  自带解释器不带 pip，hwbox 靠 `vllm` 命令或「哪个 python3 里有 vllm」来认）；
  ④*模型下载* —— 模型不随 hwbox 分发，清单里每个模型都直连 **hf-mirror.com**（国内镜像），
  给网页链接和现成的 `HF_ENDPOINT=... hf download` 命令，自己下；下到 `~/models` 后运行时自动认出来；
  页面底部用一张表讲清每个数字的口径和它不能说明什么
- **测试页三段式**：综合跑分与压力测试统一按「状态监控（只读）→ 测试操作（可编辑）→ 结果与日志」排。
  顶部 6 个实时数字（占用 / 温度 / 频率 / 内存 / 负载 / 显卡）每秒刷新；操作区按
  **处理器 / 内存 / 磁盘 / 显卡 / 模型** 分开（模型持续推理压测在「模型测试」页单独跑），
  各自一个按钮，启动键在最显眼处；运行日志单独一段，
  自动滚动、出错标红、可导出与清空；**快速验收 / 深度调试** 两档切换，深度档才露出自定义时长、
  原始数值与更大的日志窗
- **外部工具（跟着部件走）**：95 个专业工具按部件分到**处理器 / 内存 / 磁盘 / 显卡 / 网络**
  各页末尾，看硬件的同时就能装、能跑；整套基准与系统级剖析（UnixBench、Phoronix、stress-ng、
  perf、htop…）单独归到**综合测试**页。图形版里能直接点「运行」的 49 个，输出就在页面里滚动
- **报告**：纯文本报告，或排版好的单文件 HTML / PDF，`--no-serial` 可隐藏序列号

## 外部工具（跟着部件分到各页）

hwbox 自己只做「开箱即用」的那部分。压测、烤机、内核剖析、固件刷新这些专业工具不重复造，
但会告诉你这台机器上已经有什么、缺的怎么装、能跑的直接跑。

**工具不再挤在一页里**：以前所有工具都在「外部工具」一页，看显卡的时候要跳过去翻。
现在工具跟着部件走 ——

| 看哪一页 | 这一页带哪些工具 |
|---|---|
| 处理器 | CPU-X、sysbench、cpuburn、ffmpeg、Geekbench、s-tui、stockfish…（17 个） |
| 内存 | memtest86+、memtester、STREAM、mbw、stressapptest、edac-util、decode-dimms（8 个） |
| 磁盘 | fio、iozone、bonnie++、nvme-cli、badblocks、f3、ioping、storcli、sas3flash…（磁盘 13 + RAID 3） |
| 显卡 | 驱动 / CUDA / gpu-burn、nvtop、dcgmi、cuda_memtest、NCCL、rocminfo、amdgpu_top、glmark2、vkmark…（31 个） |
| 网络 | iperf3、netperf、mtr、ethtool（4 个） |
| **综合测试** | UnixBench、Phoronix、stress-ng、stressant + 系统级观察剖析（sar、perf、htop、btop、sensors、ipmitool…） |

每页末尾那张卡片就是该部件的工具清单，按钮、命令、风险标记跟以前一样；卡片顶部多了一条
「本页 N 个包，一条命令装完」，只装这一页的，不会在处理器页把显卡驱动一起装上。

- **已装 / 未装**：按 `PATH` 里的可执行文件判断，95 个工具分 12 类
- **一键安装**：每个未装的行都有「安装」按钮，也可以一次装完**本页**源里可得的全部。
  普通用户第一次点，页面里直接弹一个密码框，输一次 sudo 密码即可（走 `sudo -S`，密码只在
  本次页面内有效，不保存、刷新即失效）；配了 NOPASSWD 的机器不弹框直接装；
  没有 sudo 的机器才退到 `pkexec` 系统授权框。不会再出现「点了没反应、也不知道在等什么」
- **烤机二进制随包自带**：`cpuburn` 和 `gpu-burn` 已把编好的二进制（含 CUDA 对比内核）
  直接打进包里，离线、无网、没装 CUDA 编译器的机器也能一键开烤，不用再联网拉源码编译
- **源码工具也能一键装**：apt 源里没有的工具（STREAM / UnixBench / cuda_memtest /
  nvbandwidth / NCCL Tests）带了编译配方，点「安装」自动拉源码→编译→装到
  `/usr/local/bin`；缺 CUDA 这类前置的会先说清楚缺什么，不会装到一半莫名失败
- **一键运行**：49 个「参数固定、单次跑完、有硬超时」的工具可以直接点「运行」，
  输出实时滚在右下角浮出来的执行窗口里；加压类要点两次（第一次变成「确认运行」）防误触
- **压测看得见**：执行窗口跟着任务跑，滚到页面任何位置都不挡视线，里面有一条实时指标：
  CPU 占用 + 折线、当前频率、CPU / 最热点温度、内存占用、GPU 利用率与温度，每秒刷新一次；
  跑 stress-ng / gpu-burn 时能直接看出「有没有真的压上去」、温度是不是在往上走
- **键盘也能一键**：网页版 `↑` `↓` 选行，`Enter` 一键跑（没装就装），`i` 安装、`r` 运行、
  `c` 复制命令、`o` 官网；终端版在任一硬件页按 `t` 直接操作**本页**工具（`↑↓` 选、`Enter`
  执行、`x` 终止），输出实时刷在操作页里，「综合测试」页按 `Enter` 进入同一套操作
- **压满全部核心**：stress-ng / sysbench / cyclictest / stressapptest / tiobench 的参数按
  实际线程数展开（`--cpu 0` 或 `{cpus}`），32 线程机器上就是 32 个 worker，不再是写死的 4 个
- **其余只给命令**：TUI 监控（nvtop / i7z / radeontop）、要填对端地址的（iperf3 / netperf）、
  要自己拼参数的（ncu / nsys）、写固件的（sas3flash）—— 这些没法替你决定参数，复制命令自己跑
- **包名会跟着发行版走**：`iozone3` 在 Arch 上叫 `iozone`，`mesa-utils` 在 Fedora 上叫
  `glx-utils`、openSUSE 上叫 `Mesa-demo-utils`，`hardinfo` 在 Fedora / Arch 上已经改名
  `hardinfo2`。这些差异查过 repology 与 Debian 归档，写死在映射表里
- **「本系无包」会单独标出来**：比如 Fedora 官方源没有 `intel-gpu-tools`、`iozone`
  （只在 RPM Fusion）、`lmbench`、`mbw`。这类条目不会塞进聚合命令里 ——
  一条 `apt install` 只要混进一个不存在的包名，整条都会失败
- **风险标注**：`只读` 随时可跑、`加压` 会占满资源、`改引导` 要重启、`写固件` 不可逆

## 硬件 → 工具映射表

「这块硬件该用哪个工具」单独整理成一张表：每类部件对应哪个页面、hwbox 自带能测到什么、
自带的缺口在哪、缺口靠哪个专业工具补、那个工具要不要 root / 要不要先编译。

| 部件 | 页面（Web / TUI） | hwbox 自带 | 外部工具 | 可一键 |
|---|---|---|---|---|
| 整机、系统与平台 | 综合测试 | 机型、主板、BIOS、负载、健康评估、报告 | 15 | 10 |
| 综合测试（整套基准与老化） | 综合测试 | 自带跑分、压力测试 | 4 | 1 |
| 处理器 | 处理器 | 多路拓扑、每核频率与使用率、缓存、跑分 | 17 | 10 |
| 内存 | 内存 | 全部插槽（含空槽）、频率、厂商、带宽实测 | 8 | 5 |
| 磁盘与文件系统 | 磁盘 | 分区、SMART、顺序与 4K 随机测速 | 13 | 8 |
| RAID 卡与 HBA | 磁盘（到块设备层） | RAID 卷作为块设备可见 | 3 | 2 |
| 显卡 | 显卡 | 全部适配器、驱动、显存、温度、利用率、CUDA | 31 | 11 |
| 网络 | 网络 | 速率、双工、地址、错误计数 | 4 | 2 |

两种看法，内容同源（都从 `hwbox/tools.py` 现算，不会跟界面不一致）：

```sh
hwbox --map        # 终端里看，带本机 ✓ 已装 / ✗ 未装，窄终端自动收列
hwbox --map-md     # Markdown，贴文档用
```

完整版（含每类工具的安装包名、跨发行版差异名、运行命令、root 要求）见
[`docs/tools-map.md`](docs/tools-map.md)，由 `./build.sh` 每次打包前自动重生成。
映射表还专门列了一节「hwbox 不管、或只做到一半的部件」——屏幕、BIOS 刷写、USB、电池、
TPM、IPMI 带外、超频，这些不装作能测。

与 Windows「图吧工具箱」的逐项对照（含不建议收录的原因）另见
[`docs/win-toolbox-parity.md`](docs/win-toolbox-parity.md)；压测 / 跑分清单（CPU、内存、磁盘、
显卡、监控、套件、网络）的逐条核对见
[`docs/stress-tools-parity.md`](docs/stress-tools-parity.md)。

## 报告

三种格式，同一份数据：

| 输出 | 用途 |
|---|---|
| `hwbox --report out.txt` | 贴工单、发聊天窗口 |
| `hwbox --report out.html` | 排版好的单文件报告，样式内联，发给谁都打得开 |
| 图形版「下载 PDF」 | 用本机 Chrome / Edge / Chromium 的 headless 打印，A4 分页 |

PDF 那条需要机器上有 Chromium 内核的浏览器；没有的话按钮会变成「PDF（需浏览器）」，
点它会给提示：打开报告后按 `Ctrl+P` → 另存为 PDF。报告里没有外链，断网也能看。

## 常用参数

```
hwbox                    终端界面
hwbox --gui              图形界面，开一个独立窗口
hwbox-gui                同上（应用菜单里那一项）
hwbox --gui --port 8800  指定端口（默认 27182）
hwbox --gui --window chrome  强制用 Chromium --app 窗口（GTK 版有毛病时用这个）
hwbox --authorize        输一次 sudo 密码，缓存内存条明细与 SMART 健康
                         （之后普通用户启动也能看到，不用再输密码）
hwbox --forget           清除这份授权缓存
sudo hwbox --gui         以 root 运行，可读 SMART、可装包不用弹授权框
hwbox --report out.txt   直接生成文本报告
hwbox --report out.html  生成排版版 HTML 报告
hwbox --dump             把所有页面打印到标准输出（开发用）
hwbox --map              硬件 → 工具映射表（带本机已装/未装）
hwbox --map-md           同一张表的 Markdown 版
hwbox --demo             用示例数据预览界面
```

服务器上开给别人看：

```
hwbox --serve                        # 监听 0.0.0.0，端口 27182，不用口令
hwbox --serve --port 8800            # 换端口
hwbox --serve --token 你的口令        # 想拦一下再加口令
hwbox --serve --host 127.0.0.1       # 只在本机，不开给外部
```

启动后会打印 `http://<本机IP>:27182/`，同一网段的机器直接用浏览器打开就行，
输入框、口令、`?t=...` 那一串都没有。

端口定在 **27182**（e = 2.718281828…，好记，也不在任何常见服务列表里）；
真被占了会自动往后顺延 5 个，启动时打印的是实际端口。
**只在可信任的网段这样开** —— 界面能读到主机名、序列号、SMART，也能触发加压任务。

环境变量 `HWBOX_PM=dnf`（或 `apt` / `yum` / `pacman` / `zypper` / `apk`）可以强行指定
按哪个发行版给包名 —— 在容器里、或者想先看看换台机器命令会长什么样时用得上。
不设就按本机实际存在的包管理器判断。

## 权限说明

内存条明细（dmidecode）和 SMART 健康（smartctl）在 Linux 上必须 root 才读得到。
hwbox 不会因此要求你「整个界面用 sudo 跑」，而是按下面的顺序自己想办法：

1. **直接读** —— 已经是 root、`smartctl` 带了 capabilities、或用户在 `disk` 组里
2. **`sudo -n`** —— 配了 NOPASSWD 的机器静默通过，绝不弹密码、绝不卡住
3. **上次授权的缓存** —— 存在 `~/.cache/hwbox/`，普通用户直接读
4. **授权一次** —— 图形版点「授权读取一次」输入 sudo 密码；终端版跑 `hwbox --authorize`

| 功能 | 普通用户 |
|---|---|
| 分区、容量、传感器、负载、CPU、显卡、网络 | 正常可读 |
| SMART 健康、内存条明细 | 已授权过就直接显示（带「缓存于 …」时间）；没授权则给出授权按钮 / 命令 |
| 装包 | 弹一次 `pkexec` 授权框；没装 pkexec 时提示用 `sudo hwbox --gui` |
| 需要 root 的工具（perf / cyclictest / storcli / memtester…） | 同上，单条命令提权，不是整个界面用 root 跑 |
| bonnie++ | 普通用户直接能跑（root 身份下自动补 `-u root`） |

授权缓存只放硬件快照（DMI 文本、smartctl JSON），目录 `0700`、文件 `0600`，
密码用完即弃、不落盘、不写日志。不想留着就 `hwbox --forget`。

`--serve` 模式下，浏览器里的授权框会把密码明文发到运行 hwbox 的那台机器（HTTP）。
同一台机器上操作，或者 SSH 里跑 `hwbox --authorize` 更稳妥。

想彻底不输密码也能读 SMART，可以把用户加进 `disk` 组，或者配一条 polkit 规则只放开
`smartctl -a` 这个只读动作。装 `smartmontools` 是读 SMART 的前提（deb 里是 Recommends）。

## 测速会写盘

磁盘测速会在目标分区建一个测试文件，写入真实数据后删除。不要在有业务压力的盘上跑，
也不要在剩余空间低于测试文件大小两倍的盘上跑。

## 开发

```
hwbox.py              入口与参数
hwbox/collect.py      处理器、内存、传感器、网络、显卡
hwbox/disk.py         块设备、分区、SMART、测速
hwbox/bench.py        跑分与评分
hwbox/health.py       健康判定（两种界面共用，保证结论一致）
hwbox/ui.py           终端渲染：宽度安全的表格、面板、整屏框架
hwbox/pages.py        终端界面各页
hwbox/tools.py        外部专业工具清单与可用性检测
hwbox/app.py          终端主循环与按键
hwbox/server.py       图形界面的本地 HTTP 服务与任务队列
hwbox/web/            图形界面的前端
hwbox/report.py       文本报告
hwbox/report_html.py  排版版 HTML 报告 / 调浏览器打印 PDF
hwbox/desktop.py      桌面窗口（GTK WebKit → Chromium --app → 浏览器）
hwbox/demo.py         示例数据（--demo）
build.sh              统一打包入口（改完源码就跑它）
packaging/build_deb.py    打 deb 与 tar.gz（自动带上内置解释器）
packaging/fetch_runtime.py  下载并裁剪内置 CPython（缓存 packaging/cache/）
packaging/verify_deb.py   安装前校验（含「没有 python3」的模拟）
```

```sh
./build.sh                                # 一条命令：语法检查 + 打 deb + tar.gz + 校验
./build.sh --install-test                 # 打包后在本机 dpkg -i（仅测试用）
python3 packaging/verify_deb.py           # 单独校验安装包
python3 hwbox.py --demo --dump            # 不接真实硬件也能看所有页面
```

第一次打包会调用 `packaging/fetch_runtime.py` 下载一份 CPython（约 30MB，只下一次），
解包时就跳过测试套件 / Tk / pip 等用不上的部分，裁到 37MB 放进包里；缓存留在
`packaging/cache/`（不进 git；重下 `--force`，清旧版和 tar `--clean`）。
没网也不影响：拉不到就退回「Depends: python3」的老包。

改完源码后直接跑 `./build.sh`，`dist/` 会覆盖生成最新的
`hwbox_<版本>_amd64.deb` 和 `hwbox-<版本>.tar.gz`，并打印 SHA256。
脚本默认**不安装、不提交、不推送**；本机安装只为测试，加 `--install-test` 才执行。
