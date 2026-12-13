#!/bin/sh
# hwbox 统一打包入口。
#
#   ./build.sh                 只打包（deb + tar.gz），不安装、不碰 git
#   ./build.sh --install-test  打包后在本机 dpkg -i，仅用于测试
#
# 约定：源码在 /home/pc/hwbox 改，成品永远落在 dist/。
# 本机安装只是测试；GitHub 只在明确要求时推送。

set -eu
cd "$(dirname "$0")"

VER=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' packaging/build_deb.py | head -1)
[ -n "$VER" ] || { echo "读不到版本号" >&2; exit 1; }

DEB="dist/hwbox_${VER}_amd64.deb"
TGZ="dist/hwbox-${VER}.tar.gz"

echo "== 1/3 语法检查 =="
python3 -m compileall -q hwbox hwbox.py
if command -v node >/dev/null 2>&1; then
    node -c hwbox/web/app.js
    echo "  Python / JS 语法 OK"
else
    echo "  Python 语法 OK（本机无 node，跳过 JS 检查）"
fi
python3 -m hwbox.toolsmap --write docs/tools-map.md >/dev/null
echo "  硬件→工具映射表已刷新：docs/tools-map.md"

echo
echo "== 2/3 打包 =="
python3 packaging/build_deb.py --verify

echo
echo "== 3/3 成品 =="
ls -lh "$DEB" "$TGZ"
echo
echo "SHA256"
sha256sum "$DEB" "$TGZ"

if [ "${1:-}" = "--install-test" ]; then
    echo
    echo "== 本机测试安装 =="
    sudo dpkg -i "$DEB"
fi

echo
echo "完成。分发时两个文件一起带走："
echo "  $DEB   Debian/Ubuntu：sudo dpkg -i $(basename "$DEB")"
echo "  $TGZ   任意发行版：tar xzf $(basename "$TGZ") && cd hwbox-$VER && ./install.sh"
