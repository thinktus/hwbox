# gpustress（Linux 版，hwbox 内嵌源码）

这里是从 `thinktus/gpustress` 复制并适配到 hwbox 的 **Linux 版**源码，
不修改上游仓库；hwbox 只把编译好的 `hwbox/bin/gpustress` 随包分发。

## 与上游的关系

| 文件 | 说明 |
|---|---|
| `gpustress.cpp` | 命令行主程序（驱动 API 直连，不链 CUDA runtime） |
| `cuda_drv.h` | `dlopen("libcuda.so.1")` 动态加载 CUDA 驱动入口 |
| `runtime_shim.h` | 基于驱动 API 的 CUDA runtime 兼容层 |
| `gfx3d.cpp` / `gfx3d.h` | Direct3D 11 伴随负载；Linux 上为桩实现，仅 Windows 可用 |
| `kernels.cu` / `lowp.h` | CUDA 内核源码与低精度软件量化参考 |
| `kernels_data.cpp` | 已嵌入的各架构 cubin + PTX 镜像表 |
| `gen_header.py` | 由 `cubins/` 生成 `kernels_data.cpp` |
| `build.sh` | hwbox 构建脚本，产物固定为 `../hwbox/bin/gpustress` |

## 构建

```sh
./gpustress-linux/build.sh              # 只用 g++，直接编译内嵌镜像（无需 nvcc）
./gpustress-linux/build.sh --kernels    # 需要 nvcc + python3，重新生成 cubin 后编译
```

Linux 版保留全部 CUDA 算力 / 显存测试模式：`stress`、`memtest`、`fill`、`bench`，
以及 `--loads` 九类负载白名单、`--preflight`、`--selftest`、JSON/CSV 输出。
**没有** `gfx`（Direct3D 11 仅 Windows 可用）和 Windows 原生窗口界面，
hwbox 用网页面板把命令行参数与实时日志包了一层。

## 在 hwbox 里怎么用

- **压力测试页**：`GPU 烤机 · gpustress` 面板，可选模式、时长、显存占比、显卡与负载。
- **显卡页**：`GPU 一键就绪` 第 ④ 步可直接运行 60 秒算力烤机；下方外部工具清单里也有条目。
- 后端接口：`GET /api/gpustress`、`POST /api/job/gpustress`（见 `hwbox/gpustress.py`）。
