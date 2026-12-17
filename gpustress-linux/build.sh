#!/bin/sh
# gpustress Linux 版构建脚本（hwbox 内嵌副本）
#
#   ./build.sh            用已嵌入的 kernels_data.cpp 直接编译 -> ../hwbox/bin/gpustress
#   ./build.sh --kernels  先用 nvcc 重新生成 cubins / kernels_data.cpp 再编译
#
# 只依赖 g++；只有 --kernels 才需要 nvcc + python3。
# 产物固定写到 ../hwbox/bin/gpustress，由 hwbox 随包分发。
set -eu
cd "$(dirname "$0")"

ROOT=$(cd .. && pwd)
OUT="$ROOT/hwbox/bin/gpustress"

if [ "${1:-}" = "--kernels" ]; then
    for t in nvcc python3; do
        if ! command -v "$t" >/dev/null 2>&1; then
            echo "[x] 找不到 $t"
            [ "$t" = "nvcc" ] && echo "    装好 Toolkit 后：export PATH=/usr/local/cuda/bin:\$PATH"
            exit 2
        fi
    done

    echo "[*] $(nvcc --version | grep -i release)"

    # 和上游 build.sh 相同的架构白名单；nvcc 没列出的会被跳过
    WANT="50 52 60 61 70 75 80 86 89 90 100 101 103 120 121"
    ARCHS="$(nvcc --list-gpu-arch 2>/dev/null | tr -d '\r' | sed -n 's/^compute_\([0-9][0-9]*\)$/\1/p' || true)"

    HIT=""
    TOPAR=""
    for a in $WANT; do
        if printf '%s\n' "$ARCHS" | grep -qx "$a"; then
            HIT="$HIT $a"
            TOPAR="$a"
        fi
    done
    if [ -z "$TOPAR" ]; then
        echo "[x] nvcc 列出的架构全都不在白名单里（或 nvcc 太老，没有 --list-gpu-arch）。"
        exit 2
    fi
    echo "[*] 架构:$HIT   （+PTX $TOPAR）"

    mkdir -p cubins
    rm -f cubins/*.cubin cubins/*.ptx
    for a in $HIT; do
        echo "    sm_$a"
        nvcc -cubin -arch=sm_"$a" -Wno-deprecated-gpu-targets -allow-unsupported-compiler \
            -o cubins/sm_"$a".cubin kernels.cu
    done
    echo "[*] PTX compute_$TOPAR"
    nvcc -ptx -arch=compute_"$TOPAR" -Wno-deprecated-gpu-targets -allow-unsupported-compiler \
        -o cubins/compute_"$TOPAR".ptx kernels.cu
    python3 gen_header.py
fi

if ! command -v g++ >/dev/null 2>&1; then
    echo "[x] 找不到 g++"
    exit 2
fi
if [ ! -f kernels_data.cpp ]; then
    echo "[x] 缺少 kernels_data.cpp；先执行 ./build.sh --kernels 生成（需要 nvcc）"
    exit 2
fi

echo "[*] 编译 hwbox 内嵌 gpustress..."
mkdir -p "$ROOT/hwbox/bin"
g++ -O2 -std=c++17 gpustress.cpp gfx3d.cpp kernels_data.cpp \
    -o "$OUT" -ldl -lpthread

echo
echo "[ok] 生成 $OUT"
ls -lh "$OUT"
echo "    自检：$OUT --selftest（需要 NVIDIA 驱动可用）"
