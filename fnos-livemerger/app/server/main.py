#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
live_merger 的飞牛 fnOS 版服务端（Web 界面）

为什么不是原来的 Tkinter 版：
  飞牛的 fpk 应用是「服务 + 浏览器窗口」，NAS 上没有 X11 显示环境，
  tkinter.Tk() 会直接抛 _tkinter.TclError: no display name and no $DISPLAY。
  所以这里保留你原程序的全部合并逻辑（自然排序、ASS 时间轴偏移合并、
  ffmpeg 命令构建、进度解析），只把 GUI 换成网页 + HTTP API。
  文件选择也改成「浏览 NAS 目录」，不用把几十 G 的录播上传到浏览器。

启动参数：
  --port     监听端口，必须与 manifest 的 service_port、app/ui/config 的 port 一致
  --data-dir 持久数据目录（$TRIM_PKGVAR），放临时文件和日志
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

# ===================================================================== 全局配置

DATA_DIR = "/tmp/livemerger"
FFMPEG = ""
FFPROBE = ""
CAPS = {"ass": False, "encoders": []}

VIDEO_EXTS = {".flv", ".mp4", ".mov", ".ts", ".mkv", ".m4v", ".f4v",
              ".avi", ".webm", ".mpg", ".mpeg", ".m2ts", ".wmv"}
ASS_EXTS = {".ass", ".ssa"}

ENCODER_LABELS = {
    "libx264": "CPU (libx264 - 兼容性最好)",
    "h264_nvenc": "NVIDIA 显卡 (h264_nvenc)",
    "h264_qsv": "Intel 核显 (h264_qsv)",
    "h264_amf": "AMD 显卡 (h264_amf)",
    "h264_videotoolbox": "Apple (h264_videotoolbox)",
}

LOG_MAX = 400

# ===================================================================== 环境探测


def _candidate_dirs() -> list[str]:
    """按优先级排列的 ffmpeg 查找目录"""
    dirs = []
    # 1) 包内自带的完整版 ffmpeg（推荐，系统自带的常是转码精简版）
    if os.environ.get("TRIM_APPDEST"):
        dirs.append(os.path.join(os.environ["TRIM_APPDEST"], "server", "bin"))
    # 2) 飞牛影视用的那份
    dirs.append("/usr/trim/lib/mediasrv")
    # 3) 系统 PATH
    dirs.append("/usr/bin")
    dirs.append("/usr/local/bin")
    return dirs


def find_bin(name: str) -> str:
    for d in _candidate_dirs():
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return shutil.which(name) or ""


def probe_caps(ff: str) -> dict:
    """探测 libass(ass 滤镜) 与可用编码器"""
    caps = {"ass": False, "encoders": []}
    if not ff:
        return caps
    try:
        out = subprocess.run([ff, "-hide_banner", "-filters"],
                             capture_output=True, text=True, timeout=20,
                             errors="replace").stdout
        for line in out.splitlines():
            if "libass" in line and " ass " in line.lower():
                caps["ass"] = True
                break
    except Exception:
        pass
    try:
        out = subprocess.run([ff, "-hide_banner", "-encoders"],
                             capture_output=True, text=True, timeout=20,
                             errors="replace").stdout
        for name in ENCODER_LABELS:
            if re.search(r"\b" + re.escape(name) + r"\b", out):
                caps["encoders"].append(name)
    except Exception:
        pass
    # 不要在这里强塞 libx264：飞牛 mediasrv 那份定制 ffmpeg 有可能因 GPL 授权
    # 不带 libx264，只留硬件编码器。塞进去只会让任务跑到一半才报 Unknown encoder。
    caps["rejected"] = []
    caps["encoders"] = validate_encoders(ff, caps["encoders"], caps["rejected"])
    return caps


def _hw_devices() -> dict:
    """探测本机有没有硬件编码需要的设备节点"""
    info = {"dri": False, "render": [], "nvidia": False, "kfd": os.path.isdir("/dev/kfd")}
    try:
        if os.path.isdir("/dev/dri"):
            names = sorted(os.listdir("/dev/dri"))
            info["render"] = [n for n in names if n.startswith("renderD")]
            info["dri"] = bool(info["render"])
    except Exception:
        pass
    info["nvidia"] = os.path.exists("/dev/nvidia0") or os.path.exists("/proc/driver/nvidia")
    return info


def validate_encoders(ff: str, compiled: list[str], rejected: list[dict]) -> list[str]:
    """
    -encoders 只说明「编译时支持」，不代表运行时能跑。
    这里对每个硬件编码器做一次 1 秒真实编码，跑不通就剔除，并记下原因。
    这样界面上列出来的都是真能用的，不会让你选完跑到一半才失败。
    """
    devs = _hw_devices()

    # 先用设备节点做一层快速判断，省掉必然失败的编码测试
    def node_reason(name: str) -> str:
        if name == "h264_nvenc" and not devs["nvidia"]:
            return "没有 NVIDIA 设备节点（/dev/nvidia0），驱动未装或未直通"
        if name in ("h264_qsv", "h264_amf", "hevc_qsv") and not devs["dri"]:
            return "没有 /dev/dri/renderD*，核显/GPU 未直通给本机"
        if name == "h264_videotoolbox" and os.uname().sysname != "Darwin":
            return "VideoToolbox 仅 macOS 可用"
        return ""

    keep: list[str] = []
    for name in compiled:
        # 软件编码器不做真实测试，直接保留
        if name == "libx264":
            keep.append(name)
            continue

        reason = node_reason(name)
        if reason:
            rejected.append({"name": name, "reason": reason})
            continue

        # 再实际压 1 秒测试画面，确认真能出帧
        try:
            r = subprocess.run(
                [ff, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                 "-i", "color=c=black:s=320x240:d=1", "-c:v", name,
                 "-f", "null", "-"],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                timeout=4, errors="replace",
            )
            if r.returncode == 0:
                keep.append(name)
            else:
                tail = (r.stderr or "").strip().splitlines()
                rejected.append({"name": name,
                                 "reason": (tail[-1][:160] if tail else "编码测试失败")})
        except Exception as exc:
            rejected.append({"name": name, "reason": f"测试超时或异常: {exc}"})

    return keep


def allowed_roots() -> list[str]:
    """允许浏览的根目录：所有存储空间 + 数据目录"""
    roots = []
    try:
        for name in sorted(os.listdir("/")):
            if re.fullmatch(r"vol\d+", name):
                roots.append("/" + name)
    except Exception:
        pass
    # 应用共享目录（如果以后在 config/resource 里声明了 data-share）
    for p in (os.environ.get("TRIM_DATA_SHARE_PATHS") or "").split(":"):
        if p and os.path.isdir(p):
            roots.append(p)
    if DATA_DIR and os.path.isdir(DATA_DIR):
        roots.append(DATA_DIR)
    return [os.path.realpath(r) for r in roots]


def is_within_allowed(path: str) -> bool:
    rp = os.path.realpath(path)
    for root in allowed_roots():
        if rp == root or rp.startswith(root + os.sep):
            return True
    return False

# ===================================================================== 核心逻辑
# 以下函数沿用 live_merger.py，未改动行为


def natural_sort_key(path: str):
    """自然排序键，确保 part2.flv 排在 part10.flv 前面"""
    name = os.path.basename(path)
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def parse_ass_time(ts: str) -> float:
    """将 ASS 时间戳 H:MM:SS.cs 解析为秒"""
    parts = ts.strip().split(":")
    if len(parts) != 3:
        return 0.0
    try:
        return int(parts[0]) * 3600.0 + int(parts[1]) * 60.0 + float(parts[2])
    except ValueError:
        return 0.0


def format_ass_time(seconds: float) -> str:
    """将秒数格式化为 ASS 时间戳 H:MM:SS.cs（避免进位产生 60.00 秒）"""
    total_cs = max(0, int(round(seconds * 100)))
    cs = total_cs % 100
    total_sec = total_cs // 100
    sec = total_sec % 60
    total_min = total_sec // 60
    minute = total_min % 60
    hour = total_min // 60
    return f"{hour}:{minute:02d}:{sec:02d}.{cs:02d}"


def read_text_file(path: str) -> str:
    """兼容 UTF-8 BOM、UTF-8 和 GBK 编码读取 ASS 文件"""
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            with open(path, "r", encoding=enc) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def get_video_duration(video_path: str) -> float:
    """获取视频精确时长（秒）。优先 ffprobe，缺失时退回解析 ffmpeg -i 的 Duration"""
    if FFPROBE:
        r = subprocess.run(
            [FFPROBE, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", video_path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
        )
        if r.returncode == 0:
            try:
                return float(r.stdout.strip())
            except ValueError:
                pass
    # 回退：ffmpeg -i 输出里找 Duration: 00:00:12.34
    r = subprocess.run([FFMPEG, "-hide_banner", "-i", video_path],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       text=True, encoding="utf-8", errors="replace")
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr or "")
    if not m:
        raise RuntimeError(f"无法读取视频时长: {os.path.basename(video_path)}")
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def merge_ass_files(ass_paths: list[str], output_ass_path: str, offsets: list[float]) -> None:
    """合并单个或多个 ASS 文件，并按 offsets 偏移时间轴"""
    header_lines: list[str] = []
    dialogue_lines: list[str] = []

    for idx, ass_path in enumerate(ass_paths):
        content = read_text_file(ass_path)
        lines = content.splitlines()
        offset = offsets[idx] if idx < len(offsets) else 0.0

        in_events = False
        format_seen = False

        for line in lines:
            stripped = line.strip()
            if stripped.lower() == "[events]":
                in_events = True
                if idx == 0:
                    header_lines.append(line)
                continue

            if not in_events:
                if idx == 0:
                    header_lines.append(line)
                continue

            if stripped.lower().startswith("format:"):
                format_seen = True
                if idx == 0:
                    header_lines.append(line)
                continue

            if stripped.startswith("Dialogue:"):
                prefix, rest = line.split(":", 1)
                fields = rest.split(",", 9)
                if len(fields) >= 10:
                    fields[1] = format_ass_time(parse_ass_time(fields[1]) + offset)
                    fields[2] = format_ass_time(parse_ass_time(fields[2]) + offset)
                    dialogue_lines.append(f"{prefix}:{','.join(fields)}")
                else:
                    dialogue_lines.append(line)
            elif idx == 0 and not format_seen:
                header_lines.append(line)

    with open(output_ass_path, "w", encoding="utf-8-sig", newline="\n") as f:
        f.write("\n".join(header_lines))
        f.write("\n")
        f.write("\n".join(dialogue_lines))
        f.write("\n")


def encoder_args(encoder: str, crf: int, preset: str = "veryfast") -> list[str]:
    """不同编码器的参数，与原程序一致；libx264 的 preset 可调（NAS 上很关键）"""
    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", str(crf)]
    if encoder == "h264_qsv":
        return ["-c:v", "h264_qsv", "-global_quality", str(crf)]
    if encoder == "h264_amf":
        return ["-c:v", "h264_amf", "-quality", "balanced",
                "-qp_i", str(crf), "-qp_p", str(crf)]
    if encoder == "h264_videotoolbox":
        return ["-c:v", "h264_videotoolbox", "-q:v", "65"]
    return ["-c:v", "libx264", "-preset", preset, "-crf", str(crf)]

# ===================================================================== 任务管理

JOB_LOCK = threading.Lock()
JOB = {
    "state": "idle",      # idle / running / done / error / stopped
    "percent": 0.0,
    "text": "就绪",
    "logs": [],
    "output": "",
    "jobId": "",
    "startedAt": 0,
    "stopping": False,    # 用户点了停止，用于区分「用户中止」和「真失败」
}
PROC = None


def log(msg: str) -> None:
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    with JOB_LOCK:
        JOB["logs"].append(line)
        if len(JOB["logs"]) > LOG_MAX:
            del JOB["logs"][: len(JOB["logs"]) - LOG_MAX]


def set_state(state: str, text: str = "", percent: float | None = None) -> None:
    with JOB_LOCK:
        JOB["state"] = state
        if text:
            JOB["text"] = text
        if percent is not None:
            JOB["percent"] = percent


def snapshot() -> dict:
    with JOB_LOCK:
        return {
            "state": JOB["state"],
            "percent": round(float(JOB["percent"]), 1),
            "text": JOB["text"],
            "output": JOB["output"],
            "jobId": JOB["jobId"],
            "logs": "\n".join(JOB["logs"][-200:]),
        }


def run_job(spec: dict) -> None:
    """在后台线程里跑完整流程"""
    global PROC
    videos = spec["videos"]
    ass_list = spec["ass"]
    out_path = spec["outputPath"]
    out_format = spec["format"]
    encoder = spec["encoder"]
    crf = spec["crf"]
    preset = spec.get("preset", "veryfast")
    auto_offset = spec["autoOffset"]

    temp_dir = tempfile.mkdtemp(prefix="livemerger_", dir=DATA_DIR)
    try:
        set_state("running", "正在分析视频时长...", 0)
        log("=" * 50)
        log(f"开始分析 {len(videos)} 个视频片段时长...")
        durations = [get_video_duration(v) for v in videos]
        total = sum(durations)
        log(f"视频总时长: {format_ass_time(total)} ({total:.2f} 秒)")

        # 1) concat 列表
        concat_file = os.path.join(temp_dir, "concat.txt")
        with open(concat_file, "w", encoding="utf-8", newline="\n") as f:
            for v in videos:
                abs_v = os.path.abspath(v).replace("\\", "/")
                f.write("file '%s'\n" % abs_v.replace("'", r"'\''"))

        # 2) 构建命令
        cmd = [FFMPEG, "-y", "-f", "concat", "-safe", "0", "-i", "concat.txt"]

        if not ass_list:
            log("未选择 ASS 弹幕，启用无损直拼模式 (-c copy)...")
            cmd += ["-c", "copy"]
        else:
            offsets = []
            if auto_offset and len(ass_list) > 1:
                acc = 0.0
                for i in range(len(ass_list)):
                    offsets.append(acc)
                    if i < len(durations):
                        acc += durations[i]
                log(f"已按视频时长自动计算 {len(ass_list)} 段 ASS 偏移时间轴。")
            else:
                offsets = [0.0] * len(ass_list)

            merged = os.path.join(temp_dir, "merged.ass")
            merge_ass_files(ass_list, merged, offsets)
            log(f"已生成合并弹幕文件，使用 [{encoder}] 烧录...")

            # fontsdir 指向包内字体目录，避免字库缺失导致弹幕变方块
            fonts_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
            vf = "ass=merged.ass:fontsdir=fonts" if os.path.isdir(fonts_dir) else "ass=merged.ass"
            cmd += ["-vf", vf, "-pix_fmt", "yuv420p"]
            cmd += encoder_args(encoder, crf, preset)
            cmd += ["-c:a", "aac", "-b:a", "192k"]

        if out_format in ("MOV", "MP4"):
            cmd += ["-movflags", "+faststart"]

        cmd.append(os.path.abspath(out_path))
        log("执行命令: " + " ".join(cmd))

        # 3) 执行并解析进度
        set_state("running", "正在处理...", 0)
        # start_new_session=True 让 ffmpeg 独立成进程组，停止时能整组干掉
        PROC = subprocess.Popen(cmd, cwd=temp_dir,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace",
                                start_new_session=True)

        time_pat = re.compile(r"time=(\d+:\d+:\d+\.\d+)")
        assert PROC.stdout is not None
        for raw in PROC.stdout:
            line = raw.strip()
            if not line:
                continue
            m = time_pat.search(line)
            if m and total > 0 and not JOB["stopping"]:
                # 已经点停止就别再刷进度，否则会把「stopped」状态覆盖成 running
                pct = min(100.0, parse_ass_time(m.group(1)) / total * 100.0)
                set_state("running", f"进度: {pct:.1f}% ({m.group(1)})", pct)
            elif any(k in line.lower() for k in ("error", "invalid", "failed", "warning")):
                log(line[:300])

        ret = PROC.wait()
        if JOB["stopping"]:
            set_state("stopped", "已停止")
            log("[中止] 任务已被用户停止")
        elif ret == 0:
            set_state("done", "处理完成", 100)
            log(f"[成功] 文件已输出至: {out_path}")
        else:
            set_state("error", "任务失败")
            log(f"[失败] FFmpeg 退出码: {ret}")
            log("提示：FLV 无损直拼遇到 HEVC/PCM 会失败，请改选 MP4/MOV 或烧录重编码。")

    except Exception as exc:
        set_state("error", "出错了")
        log(f"[异常] {exc}")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
        PROC = None
        if JOB["state"] == "running":
            set_state("done", "处理完成")

def start_job(payload: dict) -> tuple[bool, str]:
    """校验参数并启动任务"""
    global PROC
    with JOB_LOCK:
        if JOB["state"] == "running":
            return False, "已有任务在运行，请先停止"

    videos = [str(p) for p in (payload.get("videos") or [])]
    ass_list = [str(p) for p in (payload.get("ass") or [])]
    if not videos:
        return False, "请至少选择一个视频片段"
    for v in videos + ass_list:
        if not os.path.isfile(v):
            return False, f"文件不存在: {v}"
    if not is_within_allowed(videos[0]):
        return False, "路径不在允许的存储空间内"

    # 编码器校验：只用实测存在的，避免跑到一半才报 Unknown encoder
    avail = CAPS["encoders"]
    if not avail:
        return False, ("未探测到可用的 H.264 编码器（libx264 / h264_qsv / h264_nvenc 都没有）。"
                       "飞牛影视那份定制 ffmpeg 可能不带 libx264，请把完整版 ffmpeg 放到 app/server/bin/")
    enc = payload.get("encoder") or avail[0]
    if enc not in avail:
        enc = avail[0]
    if ass_list and not CAPS["ass"]:
        return False, "当前 ffmpeg 缺少 libass（ass 滤镜），无法烧录弹幕。请把完整版 ffmpeg 放到 app/server/bin/"

    fmt = (payload.get("format") or "MP4").upper()
    if fmt not in ("MOV", "MP4", "FLV"):
        fmt = "MP4"
    try:
        crf = int(payload.get("crf") or 20)
    except (TypeError, ValueError):
        crf = 20
    crf = max(14, min(30, crf))

    # 编码速度：NAS 上是纯 CPU 编码，medium 压 3 小时 1080p 会非常慢，
    # 默认 veryfast；只在白名单里取值，防止乱传参数
    preset = (payload.get("preset") or "veryfast").lower()
    if preset not in ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"):
        preset = "veryfast"

    out = (payload.get("outputPath") or "").strip()
    ext = "." + fmt.lower()
    if not out:
        out = os.path.join(os.path.dirname(videos[0]), "merged_output" + ext)
    if not out.lower().endswith(ext):
        out = os.path.splitext(out)[0] + ext
    out_dir = os.path.dirname(out)
    if not out_dir or not os.path.isdir(out_dir):
        return False, f"输出目录不存在: {out_dir}"

    with JOB_LOCK:
        JOB.update({"state": "running", "percent": 0.0, "text": "准备中...",
                    "logs": [], "output": out, "jobId": uuid.uuid4().hex[:8],
                    "startedAt": int(time.time()), "stopping": False})
    spec = {"videos": videos, "ass": ass_list, "outputPath": out,
            "format": fmt, "encoder": enc, "crf": crf,
            "preset": preset,
            "autoOffset": bool(payload.get("autoOffset"))}
    threading.Thread(target=run_job, args=(spec,), daemon=True).start()
    return True, out


def stop_job() -> str:
    """终止任务：先给整组进程发 SIGTERM，2 秒后还不退就 SIGKILL"""
    global PROC
    if not (PROC and PROC.poll() is None):
        return "no-running-job"
    with JOB_LOCK:
        JOB["stopping"] = True
    set_state("stopped", "正在中止...")

    def _kill():
        try:
            os.killpg(os.getpgid(PROC.pid), signal.SIGTERM)
        except Exception:
            try:
                PROC.terminate()
            except Exception:
                pass
        for _ in range(20):
            if PROC.poll() is not None:
                return
            time.sleep(0.1)
        try:
            os.killpg(os.getpgid(PROC.pid), signal.SIGKILL)
        except Exception:
            try:
                PROC.kill()
            except Exception:
                pass

    threading.Thread(target=_kill, daemon=True).start()
    return "ok"

# ===================================================================== HTTP 服务


PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>直播录播拼接</title>
<style>
  *{box-sizing:border-box}
  body{margin:0;font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
       background:#f4f6f9;color:#1f2329;font-size:13px}
  .wrap{max-width:1180px;margin:0 auto;padding:14px}
  header{display:flex;align-items:center;gap:10px;margin-bottom:12px;flex-wrap:wrap}
  h1{font-size:18px;margin:0}
  .badge{font-size:12px;padding:3px 9px;border-radius:20px;background:#e8f3ea;color:#1f7a35}
  .badge.warn{background:#fff3e0;color:#a35a00}
  .badge.bad{background:#fdecea;color:#b42318}
  .grid{display:grid;grid-template-columns:380px 1fr;gap:12px;align-items:start}
  .card{background:#fff;border-radius:10px;padding:12px;box-shadow:0 1px 4px rgba(0,0,0,.06)}
  .card h2{font-size:13px;margin:0 0 8px;color:#646a73;font-weight:600}
  .bar{display:flex;gap:6px;align-items:center;margin-bottom:8px;flex-wrap:wrap}
  .crumb{flex:1;font-size:12px;color:#3370ff;word-break:break-all;cursor:pointer}
  button{border:1px solid #d0d3d9;background:#fff;border-radius:6px;padding:5px 10px;
         font-size:12px;cursor:pointer}
  button:hover{background:#f2f4f7}
  button:disabled{opacity:.45;cursor:not-allowed}
  button.primary{background:#3370ff;border-color:#3370ff;color:#fff}
  button.primary:hover{background:#2b60e0}
  button.danger{color:#b42318;border-color:#f3c2be}
  ul.files{list-style:none;margin:0;padding:0;height:330px;overflow:auto;
            border:1px solid #eff0f2;border-radius:6px}
  ul.files li{display:flex;align-items:center;gap:7px;padding:5px 7px;
              border-bottom:1px solid #f5f6f8;cursor:default}
  ul.files li:hover{background:#f7f9fc}
  ul.files li .name{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  ul.files li .name.dir{color:#3370ff;cursor:pointer;font-weight:500}
  ul.files li .meta{color:#8f959e;font-size:11px}
  .lists{display:grid;grid-template-columns:1fr 1fr;gap:10px}
  ul.plist{list-style:none;margin:0;padding:0;height:150px;overflow:auto;
           border:1px solid #eff0f2;border-radius:6px;font-size:12px}
  ul.plist li{display:flex;gap:6px;padding:4px 7px;border-bottom:1px solid #f5f6f8}
  ul.plist li span{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  ul.plist li i{color:#8f959e;font-style:normal;cursor:pointer}
  .opts{display:flex;gap:14px;flex-wrap:wrap;align-items:center;margin-top:10px}
  .opts label{display:flex;align-items:center;gap:5px;font-size:12px}
  select,input[type=number],input[type=text]{border:1px solid #d0d3d9;border-radius:6px;
         padding:5px 8px;font-size:12px}
  input[type=text]{width:100%}
  .prog{height:8px;background:#eef0f3;border-radius:6px;overflow:hidden;margin:10px 0 6px}
  .prog>div{height:100%;width:0;background:#3370ff;transition:width .3s}
  pre#log{background:#0f1115;color:#c8d1dc;font-size:11.5px;line-height:1.5;
          border-radius:8px;padding:10px;height:180px;overflow:auto;margin:10px 0 0;
          font-family:Consolas,Menlo,monospace;white-space:pre-wrap;word-break:break-all}
  .row{display:flex;gap:8px;align-items:center}
  .hint{color:#8f959e;font-size:11.5px;margin-top:6px;line-height:1.6}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>直播录播拼接 &amp; ASS 弹幕烧录</h1>
    <span id="ffbadge" class="badge">检测 ffmpeg…</span>
    <span id="assbadge" class="badge">检测 libass…</span>
  </header>

  <div class="grid">
    <!-- 左：文件浏览 -->
    <div class="card">
      <h2>1. 浏览 NAS 文件</h2>
      <div class="bar">
        <button onclick="goUp()">↑ 上级</button>
        <span class="crumb" id="crumb" onclick="load('')">存储空间</span>
      </div>
      <ul class="files" id="browser"></ul>
      <div class="bar" style="margin-top:8px">
        <button class="primary" onclick="addSelected('video')">加入视频列表</button>
        <button onclick="addSelected('ass')">加入弹幕列表</button>
        <button onclick="clearSel()">清空勾选</button>
      </div>
      <div class="hint">勾选视频后点「加入视频列表」；弹幕选 .ass 文件。</div>
    </div>

    <!-- 右：列表与参数 -->
    <div class="card">
      <div class="lists">
        <div>
          <h2>2. 视频片段（按顺序拼接）</h2>
          <ul class="plist" id="vlist"></ul>
          <div class="bar" style="margin-top:6px">
            <button onclick="move('v',-1)">上移</button>
            <button onclick="move('v',1)">下移</button>
            <button onclick="sortList('v')">按文件名排序</button>
            <button onclick="removeSel('v')">移除选中</button>
            <button onclick="clearList('v')">清空</button>
          </div>
        </div>
        <div>
          <h2>3. ASS 弹幕（可选）</h2>
          <ul class="plist" id="alist"></ul>
          <div class="bar" style="margin-top:6px">
            <button onclick="move('a',-1)">上移</button>
            <button onclick="move('a',1)">下移</button>
            <button onclick="sortList('a')">按文件名排序</button>
            <button onclick="removeSel('a')">移除选中</button>
            <button onclick="clearList('a')">清空</button>
          </div>
          <label class="hint" style="display:flex;gap:6px;align-items:center;margin-top:6px">
            <input type="checkbox" id="autoOffset" checked> 多段 ASS 按视频时长自动偏移
          </label>
        </div>
      </div>

      <div class="opts">
        <label>格式
          <select id="fmt">
            <option value="MP4" selected>MP4</option>
            <option value="MOV">MOV</option>
            <option value="FLV">FLV</option>
          </select>
        </label>
        <label>编码器 <select id="enc"></select></label>
        <label>CRF <input type="number" id="crf" value="20" min="14" max="30" style="width:64px"></label>
        <label>速度
          <select id="preset">
            <option value="ultrafast">ultrafast（最快）</option>
            <option value="veryfast" selected>veryfast（推荐）</option>
            <option value="fast">fast</option>
            <option value="medium">medium（慢，画质略好）</option>
          </select>
        </label>
      </div>

      <div style="margin-top:10px">
        <label style="font-size:12px;color:#646a73">输出路径</label>
        <div class="row" style="margin-top:4px">
          <input type="text" id="outPath" placeholder="默认与首个视频同目录">
        </div>
      </div>

      <div class="prog"><div id="pbar"></div></div>
      <div class="row">
        <button class="primary" id="btnStart" onclick="startJob()">开始处理</button>
        <button class="danger" id="btnStop" onclick="stopJob()" disabled>停止任务</button>
        <span id="statusText" style="color:#646a73">就绪</span>
      </div>
      <pre id="log">等待任务…</pre>
    </div>
  </div>
</div>

<script>
const state = { cwd: "", files: [], sel: new Set(), videos: [], ass: [], encoders: [] };

/* ---------- 文件浏览 ---------- */
async function load(path) {
  const r = await fetch('api/browse?path=' + encodeURIComponent(path || ''));
  const d = await r.json();
  if (d.error) { alert(d.error); return; }
  state.cwd = d.path; state.files = d.items; state.sel.clear();
  document.getElementById('crumb').textContent = d.path || '存储空间（点此返回根）';
  renderBrowser();
}

function renderBrowser() {
  const ul = document.getElementById('browser');
  ul.innerHTML = '';
  state.files.forEach(f => {
    const li = document.createElement('li');
    const cb = document.createElement('input'); cb.type = 'checkbox';
    cb.dataset.path = f.path;
    cb.onchange = () => { cb.checked ? state.sel.add(f.path) : state.sel.delete(f.path); };
    const nm = document.createElement('span');
    nm.className = 'name' + (f.isDir ? ' dir' : '');
    nm.textContent = (f.isDir ? '📁 ' : (f.isVideo ? '🎬 ' : (f.isAss ? '💬 ' : '📄 '))) + f.name;
    if (f.isDir) nm.onclick = () => load(f.path);
    const meta = document.createElement('span');
    meta.className = 'meta';
    meta.textContent = f.isDir ? '' : f.sizeText;
    li.append(cb, nm, meta);
    ul.append(li);
  });
  if (!state.files.length) ul.innerHTML = '<li><span class="meta">此目录为空或无可显示文件</span></li>';
}

function goUp() {
  if (!state.cwd) return;
  const p = state.cwd.replace(/\/+$/, '');
  const i = p.lastIndexOf('/');
  load(i <= 0 ? '' : p.slice(0, i));
}

function clearSel() { state.sel.clear(); document.querySelectorAll('#browser input[type=checkbox]').forEach(c => c.checked = false); }

function addSelected(kind) {
  if (!state.sel.size) { alert('请先勾选文件'); return; }
  const files = state.files;
  for (const p of [...state.sel]) {
    const f = files.find(x => x.path === p);
    if (!f) continue;
    if (kind === 'video') {
      if (!f.isVideo) { alert('不是视频文件：' + f.name); continue; }
      if (!state.videos.includes(p)) state.videos.push(p);
    } else {
      if (!f.isAss) { alert('不是 ASS 文件：' + f.name); continue; }
      if (!state.ass.includes(p)) state.ass.push(p);
    }
  }
  if (!outPath.value && state.videos.length) suggestOutput();
  renderLists();
}

/* ---------- 两个列表 ---------- */
const outPath = document.getElementById('outPath');
function baseName(p) { return p.split('/').pop(); }

function suggestOutput() {
  const ext = document.getElementById('fmt').value.toLowerCase();
  const dir = state.videos[0].replace(/\/[^/]*$/, '');
  outPath.value = dir + '/merged_output.' + ext;
}

function renderLists() {
  [['v', state.videos, 'vlist'], ['a', state.ass, 'alist']].forEach(([k, arr, id]) => {
    const ul = document.getElementById(id);
    ul.innerHTML = '';
    arr.forEach((p, i) => {
      const li = document.createElement('li');
      const cb = document.createElement('input'); cb.type = 'checkbox'; cb.dataset.k = k; cb.dataset.i = i;
      const sp = document.createElement('span'); sp.textContent = String(i + 1).padStart(2, '0') + '. ' + baseName(p);
      sp.title = p;
      const del = document.createElement('i'); del.textContent = '✕';
      del.onclick = () => { arr.splice(i, 1); renderLists(); };
      li.append(cb, sp, del);
      ul.append(li);
    });
    if (!arr.length) ul.innerHTML = '<li><span style="color:#8f959e">空</span></li>';
  });
}

function selectedIdx(k) {
  return [...document.querySelectorAll(`#${k === 'v' ? 'vlist' : 'alist'} input:checked`)].map(c => +c.dataset.i);
}

function move(k, dir) {
  const arr = k === 'v' ? state.videos : state.ass;
  const idx = selectedIdx(k);
  if (idx.length !== 1) { alert('请只勾选一项再移动'); return; }
  const i = idx[0], j = i + dir;
  if (j < 0 || j >= arr.length) return;
  [arr[i], arr[j]] = [arr[j], arr[i]];
  renderLists();
}

function sortList(k) {
  const arr = k === 'v' ? state.videos : state.ass;
  arr.sort((a, b) => baseName(a).localeCompare(baseName(b), 'zh', { numeric: true }));
  renderLists();
}

function removeSel(k) {
  const arr = k === 'v' ? state.videos : state.ass;
  selectedIdx(k).sort((a, b) => b - a).forEach(i => arr.splice(i, 1));
  renderLists();
}

function clearList(k) {
  (k === 'v' ? state.videos : state.ass).length = 0;
  renderLists();
}

/* ---------- 启动 / 停止 / 轮询 ---------- */
async function startJob() {
  if (!state.videos.length) { alert('请先添加视频文件'); return; }
  const body = {
    videos: state.videos,
    ass: state.ass,
    format: document.getElementById('fmt').value,
    encoder: document.getElementById('enc').value,
    crf: +document.getElementById('crf').value,
    preset: document.getElementById('preset').value,
    autoOffset: document.getElementById('autoOffset').checked,
    outputPath: outPath.value.trim()
  };
  const r = await fetch('api/start', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const d = await r.json();
  if (!d.ok) { alert(d.message); return; }
  outPath.value = d.output;
  poll();
}

async function stopJob() {
  await fetch('api/stop', { method: 'POST' });
}

let timer = null;
function poll() {
  if (timer) return;
  timer = setInterval(async () => {
    const d = await (await fetch('api/status')).json();
    document.getElementById('pbar').style.width = d.percent + '%';
    document.getElementById('statusText').textContent = d.text;
    document.getElementById('log').textContent = d.logs || '等待任务…';
    const logEl = document.getElementById('log'); logEl.scrollTop = logEl.scrollHeight;
    const running = d.state === 'running';
    document.getElementById('btnStart').disabled = running;
    document.getElementById('btnStop').disabled = !running;
  }, 1000);
}

/* ---------- 初始化 ---------- */
async function init() {
  const env = await (await fetch('api/env')).json();
  state.encoders = env.encoders;
  const eb = document.getElementById('ffbadge');
  eb.textContent = env.ffmpeg ? ('ffmpeg: ' + env.ffmpeg) : '未找到 ffmpeg';
  eb.className = 'badge' + (env.ffmpeg ? '' : ' bad');
  // 把被剔除的硬件编码器和原因挂在 tooltip 上，鼠标悬停就能看到为什么不给选
  if (env.rejectedEncoders && env.rejectedEncoders.length) {
    eb.title = '已自动剔除不可用的硬件编码器：\n' +
      env.rejectedEncoders.map(r => r.name + ' — ' + r.reason).join('\n');
    eb.textContent += '（部分硬件编码器不可用，悬停查看）';
  }
  const ab = document.getElementById('assbadge');
  ab.textContent = env.assFilter ? 'libass 可用（可烧录弹幕）' : 'libass 缺失（只能无损直拼）';
  ab.className = 'badge' + (env.assFilter ? '' : ' warn');

  const sel = document.getElementById('enc');
  sel.innerHTML = '';
  if (!env.encoders.length) {
    const o = document.createElement('option');
    o.textContent = '无可用 H.264 编码器（请放完整版 ffmpeg）';
    o.disabled = true;
    sel.append(o);
    eb.className = 'badge warn';
  }
  env.encoders.forEach(e => {
    const o = document.createElement('option');
    o.value = e; o.textContent = env.encoderLabels[e] || e;
    sel.append(o);
  });
  document.getElementById('fmt').onchange = () => { if (outPath.value) suggestOutput(); };
  // 支持 ?path=/vol1/media 直接打开指定目录
  const q = new URLSearchParams(location.search).get('path') || '';
  load(q);
  poll();
}
init();
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "LiveMerger/1.0"
    protocol_version = "HTTP/1.1"

    # ---------------- 响应工具 ----------------

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _html(self, text, code=200):
        body = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        print("[%s] %s" % (time.strftime("%H:%M:%S"), fmt % args), flush=True)

    # ---------------- 路由 ----------------

    def do_GET(self):
        u = urlparse(self.path)
        p = u.path
        if p in ("/", "/index.html"):
            return self._html(PAGE)
        if p == "/api/env":
            return self._json({
                "ffmpeg": FFMPEG, "ffprobe": FFPROBE,
                "assFilter": CAPS["ass"], "encoders": CAPS["encoders"],
                "encoderLabels": ENCODER_LABELS,
                "rejectedEncoders": CAPS.get("rejected", []),
                "dataDir": DATA_DIR, "roots": allowed_roots(),
            })
        if p == "/api/browse":
            return self._browse(parse_qs(u.query).get("path", [""])[0])
        if p == "/api/status":
            return self._json(snapshot())
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        p = urlparse(self.path).path
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            payload = {}
        if p == "/api/start":
            ok, msg = start_job(payload)
            return self._json({"ok": ok, "message": msg, "output": msg if ok else ""})
        if p == "/api/stop":
            return self._json({"ok": True, "message": stop_job()})
        return self._json({"error": "not found"}, 404)

    # ---------------- 目录浏览 ----------------

    def _browse(self, raw_path: str):
        path = unquote(raw_path)
        if not path:
            roots = allowed_roots()
            items = [{"name": os.path.basename(r) or r, "path": r, "isDir": True,
                      "sizeText": "", "isVideo": False, "isAss": False} for r in roots]
            return self._json({"path": "", "items": items})

        if not is_within_allowed(path):
            return self._json({"error": "路径不在允许的存储空间内"}, 403)
        if not os.path.isdir(path):
            return self._json({"error": "不是目录"}, 400)

        items = []
        try:
            for name in sorted(os.listdir(path), key=natural_sort_key):
                if name.startswith(".") or name.startswith("@"):
                    continue
                full = os.path.join(path, name)
                try:
                    if os.path.isdir(full):
                        items.append({"name": name, "path": full, "isDir": True,
                                      "sizeText": "", "isVideo": False, "isAss": False})
                    elif os.path.isfile(full):
                        ext = os.path.splitext(name)[1].lower()
                        size = os.path.getsize(full)
                        items.append({
                            "name": name, "path": full, "isDir": False,
                            "sizeText": human_size(size),
                            "isVideo": ext in VIDEO_EXTS,
                            "isAss": ext in ASS_EXTS,
                        })
                except OSError:
                    continue
        except OSError as e:
            return self._json({"error": str(e)}, 400)

        # 目录在前，视频类文件排前面，其余文件也列出但不可加
        items.sort(key=lambda x: (not x["isDir"], not x["isVideo"], not x["isAss"], natural_sort_key(x["name"])))
        return self._json({"path": path, "items": items})


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}PB"

# ===================================================================== 入口


def main() -> None:
    global DATA_DIR, FFMPEG, FFPROBE, CAPS
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 18081)))
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--data-dir", dest="data_dir",
                    default=os.environ.get("DATA_DIR", "/tmp/livemerger"))
    a = ap.parse_args()

    DATA_DIR = a.data_dir
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(os.path.join(DATA_DIR, "tmp"), exist_ok=True)
    tempfile.tempdir = os.path.join(DATA_DIR, "tmp")

    FFMPEG = find_bin("ffmpeg")
    FFPROBE = find_bin("ffprobe")
    CAPS = probe_caps(FFMPEG)

    print(f"ffmpeg={FFMPEG or 'N/A'} ffprobe={FFPROBE or 'N/A'}", flush=True)
    print(f"libass={CAPS['ass']} encoders={CAPS['encoders']}", flush=True)
    print(f"allowed roots={allowed_roots()}", flush=True)
    if not FFMPEG:
        print("[警告] 未找到 ffmpeg，应用会启动但无法处理视频；"
              "请把静态 ffmpeg 放到 app/server/bin/", flush=True)

    httpd = ThreadingHTTPServer((a.host, a.port), Handler)
    httpd.daemon_threads = True
    print(f"listening on {a.host}:{a.port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
