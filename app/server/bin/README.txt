# 这里放「完整版」ffmpeg 可执行文件（可选，但强烈建议）

应用会按下面顺序找 ffmpeg，找到第一个就用：

1. `本目录/ffmpeg`  ← 你自己放进来的一份
2. `/usr/trim/lib/mediasrv/ffmpeg`（飞牛影视用的那份）
3. `/usr/bin/ffmpeg`
4. PATH 里的 ffmpeg

## 为什么要自己放一份

飞牛自带的 ffmpeg 是**转码精简版**，很可能**没有 `ass` 滤镜（libass）**。
没有它就烧不了弹幕，界面右上角会显示「libass 缺失」，此时只能做无损直拼。

## 怎么放

1. 下载对应架构的静态构建（本机架构先确认：`uname -m`，x86_64 还是 aarch64）：
   - <https://johnvansickle.com/ffmpeg/>（x86_64 / arm64 静态包）
   - 或 <https://github.com/BtbN/FFmpeg-Builds/releases>
2. 解压后把 `ffmpeg`（有 `ffprobe` 就一起）拷到本目录：
   ```bash
   cp ffmpeg ffprobe /var/apps/livemerger/target/server/bin/
   chmod +x /var/apps/livemerger/target/server/bin/ffmpeg
   ```
3. 在应用中心把「直播录播拼接」停一下再启动，页面右上角应该变成
   `ffmpeg: .../server/bin/ffmpeg` + `libass 可用`。

## 验证是否带 libass

```bash
/var/apps/livemerger/target/server/bin/ffmpeg -hide_banner -filters | grep " ass "
```

输出里出现一行含 `libass` 的 `ass  V->V  Render ASS subtitles...` 就成了。

> 打包阶段就把 ffmpeg 放进 `app/server/bin/` 也可以，这样装完即用；
> 代价是 fpk 体积会多 30~80 MB，且必须和 NAS 架构一致。
