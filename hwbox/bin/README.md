# 随包内置的烤机二进制

这个目录里的文件是**随 hwbox 一起打包**的，目的是让 `cpuburn` 和 `gpu-burn`
两个工具在没有网络、没有 git、没有编译器的机器上也能「一键运行」——
不再依赖联网 `git clone` + 现场编译的配方。

| 文件 | 来源 | 说明 |
|---|---|---|
| `cpuburn` | patrickmn/cpuburn（Go 静态二进制） | 烧满所有核，`-u N` 每 N 秒打印一次进度；默认烧到被杀掉 |
| `gpu_burn` | wilicc/gpu-burn（CUDA） | CUDA 满载烤机；运行时用 `-c compare.fatbin` 指定内核对比模块 |
| `compare.fatbin` | 上面源码里的 `compare.cu` 编出 | `nvcc -arch=compute_75 -fatbin compare.cu` 生成；sm_75 PTX，新卡 JIT 运行 |

权限：`cpuburn`、`gpu_burn` 为 `755`，`compare.fatbin` 为 `644`。

这些二进制是 **x86-64 ELF**（因此 deb 包架构标为 `amd64`，不是 `all`）。
`hwbox/tools.py` 通过 `bundled_path()` 找到它们，`gui_argv()` 直接用全路径运行。
更新二进制：替换本目录文件后重跑 `./build.sh` 重新打包即可。
