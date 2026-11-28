#!/bin/bash
#
# check-env.sh —— 在飞牛 NAS 上一键体检「这个 ffmpeg 能不能烧弹幕」
#
# 用法（SSH 登录飞牛后执行）：
#   bash check-env.sh
#
# 它只读不写，不会改任何东西，可以放心跑。
#

echo "==================== 1. 系统架构 ===================="
uname -m
echo

echo "==================== 2. ffmpeg 候选（按应用查找顺序） ===================="
CANDIDATES=(
  "/var/apps/livemerger/target/server/bin/ffmpeg"
  "/usr/trim/lib/mediasrv/ffmpeg"
  "/usr/bin/ffmpeg"
)
FF=""
for p in "${CANDIDATES[@]}"; do
  if [ -x "$p" ]; then
    v="$("$p" -version 2>/dev/null | head -1 | cut -c1-72)"
    printf "  [有] %s\n       %s\n" "$p" "$v"
    [ -z "$FF" ] && FF="$p"
  else
    printf "  [无] %s\n" "$p"
  fi
done
if [ -z "$FF" ]; then
  echo
  echo "!! 三处都没找到 ffmpeg，应用跑不起来。请先放一份到 /var/apps/livemerger/target/server/bin/"
  exit 1
fi
echo
echo ">> 应用会优先使用：$FF"
echo

echo "==================== 3. 关键能力：libass（烧弹幕必需） ===================="
if "$FF" -hide_banner -filters 2>/dev/null | grep -E "[[:space:]]ass[[:space:]]" | grep -qi "libass"; then
  echo "  ✓ ass 滤镜存在（libass 可用）→ 可以烧录 ASS 弹幕"
  ASS_OK=1
else
  echo "  ✗ 没有 ass 滤镜 → 只能做「无损直拼」，选 ASS 会被应用拒绝"
  echo "    修复：下一份带 libass 的完整静态 ffmpeg，放到"
  echo "          /var/apps/livemerger/target/server/bin/ffmpeg"
  ASS_OK=0
fi
echo

echo "==================== 4. 可用编码器 ===================="
ENCODERS="$("$FF" -hide_banner -encoders 2>/dev/null)"
found=0
for e in libx264 h264_qsv h264_nvenc h264_amf h264_videotoolbox; do
  if echo "$ENCODERS" | grep -qE "[[:space:]]${e}[[:space:]]"; then
    echo "  ✓ $e"
    found=1
  fi
done
[ "$found" -eq 0 ] && echo "  ✗ 一个 H.264 编码器都没有！这份 ffmpeg 无法重编码"

# 顺便看看有没有 HEVC 编码器（可选）
for e in libx265 hevc_qsv hevc_nvenc; do
  echo "$ENCODERS" | grep -qE "[[:space:]]${e}[[:space:]]" && echo "  · $e（可选）"
done
echo

echo "==================== 5. ffprobe 是否同目录 ===================="
DIR="$(dirname "$FF")"
if [ -x "${DIR}/ffprobe" ]; then
  echo "  ✓ ${DIR}/ffprobe 存在"
else
  echo "  ! ${DIR}/ffprobe 不存在 → 应用会自动回退用 \`ffmpeg -i\` 解析时长（能正常工作，只是稍慢）"
fi
echo

echo "==================== 6. 动态库依赖（决定能不能拷走） ===================="
if command -v ldd >/dev/null 2>&1; then
  missing="$(ldd "$FF" 2>/dev/null | grep "not found" || true)"
  if [ -n "$missing" ]; then
    echo "  ! 有缺失依赖，这份 ffmpeg 只能在原地用，不要拷到别处："
    echo "$missing" | sed 's/^/    /'
  else
    echo "  ✓ 依赖齐全（但仍建议原地使用，别随便拷）"
  fi
else
  echo "  (没有 ldd，跳过)"
fi
echo

echo "==================== 7. 字体（弹幕不成方块的关键） ===================="
if command -v fc-list >/dev/null 2>&1; then
  n="$(fc-list 2>/dev/null | wc -l)"
  echo "  系统字体数：$n"
  [ "$n" -lt 5 ] && echo "  ! 字体很少，ASS 里用到的字体若缺失会显示成方块。把字体放进 /var/apps/livemerger/target/server/fonts/"
else
  echo "  (没有 fontconfig/fc-list，libass 可能找不到字体)"
fi
echo

echo "==================== 8. 硬件加速设备 ===================="
[ -d /dev/dri ] && echo "  ✓ /dev/dri 存在：$(ls /dev/dri 2>/dev/null | tr '\n' ' ')" || echo "  · 没有 /dev/dri（纯 CPU 编码，正常）"
echo

echo "==================== 结论 ===================="
if [ "$ASS_OK" -eq 1 ] && [ "$found" -eq 1 ]; then
  echo "  ✅ 这份 ffmpeg 够用：弹幕烧录 + 重编码都能跑。"
  echo "    直接装应用即可，不需要额外放 ffmpeg。"
  echo "    唯一注意：ASS 里用到的字体要存在于系统（或放进 server/fonts/）。"
else
  echo "  ⚠️  这份 ffmpeg 不够用，需要自己放一份完整版："
  [ "$ASS_OK" -eq 0 ] && echo "     - 缺 libass：烧不了弹幕"
  [ "$found" -eq 0 ] && echo "     - 缺 H.264 编码器：重编码跑不了"
  echo
  echo "    做法："
  echo "      1) uname -m 确认架构（x86_64 / aarch64）"
  echo "      2) 下载对应架构的静态构建："
  echo "         https://johnvansickle.com/ffmpeg/   或"
  echo "         https://github.com/BtbN/FFmpeg-Builds/releases"
  echo "      3) 解压后把 ffmpeg / ffprobe 放到"
  echo "         /var/apps/livemerger/target/server/bin/"
  echo "         chmod +x 该文件"
  echo "      4) 应用中心里把应用停一下再启动，重新看界面右上角状态"
fi
echo
