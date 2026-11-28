# Fnos-livemerger
Live and Recorded Video Splicing &amp; ASS Subtitle Burning —— Feiniu fnOS Application
飞牛 fnOS NAS 直播录播片段拼接工具，支持 ASS 弹幕自动时间偏移、弹幕烧录、无损快速拼接

[简体中文](README.md) | [English](README.en.md) 

## ✨ 功能特性

- 🎬 **直播片段拼接**：支持 FLV/MP4 等录播文件，两种拼接模式
  - 无损直拼（`-c copy`，速度极快，不重新编码）
  - 重编码拼接（支持 ASS 弹幕烧录，自动对齐弹幕时间轴）
- 📝 **ASS 弹幕自动偏移合并**：多段视频对应的弹幕文件自动计算时间偏移，合并后弹幕时间正确
- ⚙️ **编码器自动探测**：自动识别 NAS 可用编码器，自动过滤不可用硬件编码器（qsv/nvenc/amf）
- 🌐 **Web 网页端操作**：无需桌面 GUI，浏览器直接在飞牛 NAS 内操作，浏览 NAS 目录、提交任务、查看实时进度、终止任务
- 📊 **任务进度实时显示**：解析 ffmpeg 输出，实时展示编码进度
- 📁 **适配飞牛 fnOS fpk 规范**，一键打包安装，适配飞牛应用中心

![UI预览](ui-preview.png "Web UI Screenshot")

## 🧰 环境要求

- 设备：飞牛 fnOS NAS（x86_64 架构）
- 内置 FFmpeg：`ffmpeg version 8.1.1-mediasrv`（需要内置 libass 滤镜，本项目已适配该版本）
- 内置 ffprobe（和 ffmpeg 同目录）
- Python3（fnOS 自带）

> 
> 环境检测脚本：`bash tools/check-env.sh`，一键检测 libass、编码器、字体依赖

## 📦 安装方式

### 方式 1：飞牛应用中心手动安装（推荐）

1. 下载打包好的 `livemerger-1.0.0.fpk`
2. 打开飞牛应用中心 → 左下角【手动安装】→ 上传 fpk 包
3. 跟随向导完成安装，桌面会出现应用图标
4. 点击图标打开 Web 管理界面

### 方式 2：自行打包（fnpack）
```
# SSH登录fnOS，下载对应架构fnpack
curl -o /root/fnpack https://static2.fnnas.com/fnpack/fnpack-1.3.3-linux-amd64
chmod +x /root/fnpack

# 进入项目目录
cd /path/to/fnos-livemerger
# 打包（自用调试加 --nosign）
/root/fnpack build --nosign
```

打包完成后根目录生成 `livemerger-*.fpk`

## 📖 使用说明

1. 打开网页界面，左侧浏览 NAS 存储目录，选中录播视频
2. 按播放顺序添加视频片段，同时绑定对应的 ASS 弹幕文件
3. 选择拼接模式：
   - 【无损拼接】：**不支持弹幕**，秒级完成，仅适合单纯视频合并
   - 【重编码 + 弹幕烧录】：自动合并偏移 ASS 弹幕，可选择编码器、CRF 画质、编码速度 preset
4. 提交任务，页面实时查看进度；支持随时终止编码任务
5. 输出文件保存在你选择的目标目录

> 
> ⚠️ 弹幕方块问题：ASS 字幕指定字体在 NAS 系统不存在时会渲染方块，把字体文件放入 `app/server/fonts/` 目录即可

## 📂 项目目录结构（fnpack 规范）

```
fnos-livemerger/
├── manifest                 # fpk应用清单（key=value格式）
├── ICON.PNG / ICON_256.PNG  # 应用图标
├── config/
│   ├── privilege            # 运行权限配置
│   └── resource             # 资源声明
├── cmd/
│   └── main                 # 应用生命周期脚本 start/stop/status
├── wizard/install           # 安装向导配置
├── app/
│   ├── ui/config            # 网页iframe入口配置
│   └── server/
│       ├── main.py          # Web服务核心（视频拼接逻辑）
│       └── fonts/           # 备用字体目录
├── tools/
│   └── check-env.sh         # 环境检测脚本
├── build.sh                 # 打包校验脚本
├── .gitignore
└── README.md
```

## ⚠️ 注意事项

1. 硬件编码器：即使 ffmpeg 显示支持 nvenc/qsv/amf，**无对应硬件直通时无法使用**，程序会自动过滤，仅保留可用编码器
2. 无损拼接限制：仅支持编码参数一致的连续视频片段，参数不一致会失败
3. 权限：默认使用 root 运行，方便读写 NAS 全部存储卷；生产分发建议修改为 package 用户并配置目录 ACL

## 📜 License

MIT License

## 📝 开发备注

- 软件由AI制作
- 原逻辑：Windows Tkinter GUI 直播拼接工具，移植为 fnOS Web 服务版，**核心拼接 & 弹幕偏移算法完全保留**
- 优先调用飞牛自带 `/usr/trim/lib/mediasrv/ffmpeg`，不需要额外内置 ffmpeg 二进制
