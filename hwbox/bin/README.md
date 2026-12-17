# 随包内置的烤机二进制

这个目录里的文件是**随 hwbox 一起打包**的，目的是让 `cpuburn` 和内嵌的 Linux 版
`gpustress` 在没有网络、没有 git、没有编译器的机器上也能「一键运行」——
不再依赖联网 `git clone` + 现场编译的配方。

| 文件 | 来源 | 说明 |
|---|---|---|
| `cpuburn` | patrickmn/cpuburn（Go 静态二进制） | 烧满所有核，`-u N` 每 N 秒打印一次进度；默认烧到被杀掉 |
| `gpustress` | thinktus/gpustress（Linux 版，源码在 `gpustress-linux/`） | 内嵌算力 / 显存烤机：`stress` / `memtest` / `fill` / `bench`，驱动 API 直连、CPU 逐位校验；Linux 无 Direct3D `gfx` |

权限：`cpuburn`、`gpustress` 为 `755`。

这些二进制是 **x86-64 ELF**（因此 deb 包架构标为 `amd64`，不是 `all`）。
`hwbox/tools.py` 通过 `bundled_path()` 找到它们，`gui_argv()` 直接用全路径运行。
`gpustress` 更新方式：改 `gpustress-linux/` 源码后执行 `./gpustress-linux/build.sh`
（重新生成 cubin 用 `--kernels`），再跑 `./build.sh` 重新打包。
其他二进制：替换本目录文件后重跑 `./build.sh` 重新打包即可。
