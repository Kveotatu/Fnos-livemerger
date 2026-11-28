#!/bin/bash
#
# build.sh —— 一键校验 + 打包 fpk
#
# 用法：
#   ./build.sh                      # 在工程目录里打包
#   FPK_VERSION=1.0.1 ./build.sh    # 临时改版本号再打包
#
# 前提：本机已有 fnpack（https://developer.fnnas.com/docs/cli/fnpack/ 下载对应架构）
#       Linux/macOS 安装：chmod +x fnpack-*; sudo mv fnpack-* /usr/local/bin/fnpack；fnpack --help
#
set -euo pipefail

cd "$(dirname "$0")"

APPNAME="$(grep -E '^appname[[:space:]]*=' manifest | head -1 | cut -d= -f2- | xargs)"
VERSION="$(grep -E '^version[[:space:]]*=' manifest | head -1 | cut -d= -f2- | xargs)"
VERSION="${FPK_VERSION:-$VERSION}"

echo "==> 应用：${APPNAME}  版本：${VERSION}"

# ---------- 1. 前置检查 ----------
[ -f manifest ]                         || { echo "错误：缺 manifest" >&2; exit 1; }
[ -f config/privilege ]                 || { echo "错误：缺 config/privilege" >&2; exit 1; }
[ -f config/resource ]                  || { echo "错误：缺 config/resource" >&2; exit 1; }
[ -f ICON.PNG ]                         || { echo "错误：缺 ICON.PNG（64x64）" >&2; exit 1; }
[ -f ICON_256.PNG ]                     || { echo "错误：缺 ICON_256.PNG（256x256）" >&2; exit 1; }
[ -d app ]                              || { echo "错误：缺 app 目录" >&2; exit 1; }
[ -d cmd ]                              || { echo "错误：缺 cmd 目录" >&2; exit 1; }
[ -d wizard ]                           || { echo "错误：缺 wizard 目录" >&2; exit 1; }
[ -d app/ui ]                           || { echo "错误：manifest 声明了 desktop_uidir=ui，app/ui 必须存在" >&2; exit 1; }

# ---------- 2. 格式检查 ----------
echo "==> 校验 JSON"
for f in config/privilege config/resource app/ui/config wizard/install; do
    [ -f "$f" ] || continue
    python3 -c "import json,sys; json.load(open(sys.argv[1], encoding='utf-8'))" "$f" \
        || { echo "错误：$f 不是合法 JSON" >&2; exit 1; }
done

echo "==> 校验 shell 语法"
for f in cmd/*; do
    [ -f "$f" ] || continue
    bash -n "$f" || { echo "错误：$f 语法有误" >&2; exit 1; }
done

echo "==> 校验端口一致性（manifest / ui 入口 / cmd/main 必须一致）"
M_PORT="$(grep -E '^service_port' manifest | head -1 | cut -d= -f2 | xargs)"
U_PORT="$(python3 - <<'PY'
import json
d = json.load(open('app/ui/config', encoding='utf-8'))['.url']
print(next(iter(d.values()))['port'])
PY
)"
C_PORT="$(grep -E '^PORT=' cmd/main | head -1 | cut -d= -f2 | xargs)"
if [ "$M_PORT" != "$U_PORT" ] || [ "$M_PORT" != "$C_PORT" ]; then
    echo "错误：端口不一致 manifest=$M_PORT ui=$U_PORT cmd/main=$C_PORT" >&2
    exit 1
fi
echo "  端口统一为 $M_PORT"

echo "==> 校验 Python 语法"
python3 -m py_compile app/server/*.py && echo "  python ok"

# ---------- 3. 写执行权限 ----------
chmod +x cmd/* 2>/dev/null || true

# ---------- 4. 打包 ----------
command -v fnpack >/dev/null 2>&1 || {
    echo "错误：找不到 fnpack。请下载对应架构的二进制（https://developer.fnnas.com/docs/cli/fnpack/）" >&2
    echo "      放到 /usr/local/bin/fnpack 并 chmod +x，再重新执行 ./build.sh" >&2
    exit 1
}
echo "==> fnpack build"
fnpack build

# ---------- 5. 汇总产物 ----------
echo
echo "==> 产物："
ls -lh ./*.fpk 2>/dev/null || ls -lh ./dist*/*.fpk 2>/dev/null || find . -name '*.fpk' -maxdepth 3
echo
echo "下一步：打开飞牛「应用中心 → 手动安装」，上传上面这个 .fpk。"
