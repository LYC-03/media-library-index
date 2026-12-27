#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
素材库索引工具 —— 给短视频剪辑师和创作者用的免费开源小工具。

素材按「出镜人 / 选题」文件夹越堆越多，哪些还没剪、哪些是存片、
哪些已发布，人脑记不住。本工具扫一遍素材库，输出 Markdown 索引
报告和 CSV，可直接贴进飞书，也可以整份发给 AI 排剪辑计划。

用法：
    python tool.py 素材库路径
    python tool.py 素材库路径 --out 输出目录
    python tool.py 素材库路径 --no-duration
    python tool.py subtitle 字幕.srt --width 14

只用 Python 标准库，零依赖。中文路径不乱码。
时长用 ffprobe 读取，没有 ffprobe 自动跳过，不报错。
"""

import argparse
import csv
import json
import os
import time
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

MEDIA_EXTS = {
    ".mp4", ".mov", ".mkv", ".avi", ".wmv", ".flv", ".webm", ".m4v",
    ".mp3", ".wav", ".m4a", ".aac", ".flac",
}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic"}
# 先判已发布再判成片，因为「成片已发布」应算已发布
PUBLISHED_KEYWORDS = ("已发布", "已發佈", "published")
FINISHED_KEYWORDS = ("成片", "成品", "finished", "export")
SKIP_DIRS = {".git", "__pycache__", "node_modules",
             "$RECYCLE.BIN", "System Volume Information"}


def ensure_utf8_stdout():
    """Windows 控制台默认编码容易乱码，强制用 UTF-8。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def fmt_size(num_bytes):
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024


def fmt_duration(seconds):
    if seconds is None:
        return "-"
    seconds = int(round(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def fmt_time(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else "-"


class DurationReader:
    """用 ffprobe 读视频时长；没有 ffprobe 或读失败都返回 None。"""

    def __init__(self, enabled=True):
        self.ffprobe = shutil.which("ffprobe") if enabled else None
        self.cache = {}

    @property
    def available(self):
        return self.ffprobe is not None

    def duration(self, path):
        if not self.available:
            return None
        key = str(path)
        if key in self.cache:
            return self.cache[key]
        result = None
        try:
            proc = subprocess.run(
                [self.ffprobe, "-v", "error", "-show_entries",
                 "format=duration", "-of",
                 "default=noprint_wrappers=1:nokey=1", str(path)],
                capture_output=True, text=True, timeout=15)
            if proc.stdout.strip():
                result = float(proc.stdout.strip())
        except Exception:
            result = None
        self.cache[key] = result
        return result


def classify_folder(name):
    """按文件夹名判断是不是成片/已发布类文件夹。"""
    lower = name.lower()
    if any(k in name or k in lower for k in PUBLISHED_KEYWORDS):
        return "published"
    if any(k in name or k in lower for k in FINISHED_KEYWORDS):
        return "finished"
    return None


def _walk(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d not in SKIP_DIRS and not d.startswith(".")]
        yield dirpath, dirnames, filenames


def collect_finished_names(root):
    """收集成片库/已发布文件夹里的文件名（成片以选题命名）。"""
    published, finished = set(), set()
    for dirpath, _dirnames, filenames in _walk(root):
        kind = classify_folder(Path(dirpath).name)
        if kind is None:
            continue
        target = published if kind == "published" else finished
        for fn in filenames:
            stem = Path(fn).stem.strip()
            if stem:
                target.add(stem)
    return published, finished


def scan_topic(topic_dir, reader):
    """统计一个选题：素材/图片/其他文件数、大小、时长、最新修改。"""
    stat = {"media": 0, "images": 0, "others": 0, "size": 0,
            "duration": None, "latest": 0,
            "has_finished_sub": False, "has_published_sub": False}
    total_dur, got_dur = 0.0, False
    for dirpath, _dirnames, filenames in _walk(topic_dir):
        sub_kind = None
        for part in Path(dirpath).relative_to(topic_dir).parts:
            sub_kind = classify_folder(part) or sub_kind
        if sub_kind == "published":
            stat["has_published_sub"] = True
        elif sub_kind == "finished":
            stat["has_finished_sub"] = True
        for fn in filenames:
            if fn.startswith("."):
                continue
            fpath = Path(dirpath) / fn
            try:
                st = fpath.stat()
            except OSError:
                continue
            stat["latest"] = max(stat["latest"], st.st_mtime)
            if sub_kind is not None:
                continue  # 成片/已发布子目录里的文件不算素材
            stat["size"] += st.st_size
            ext = fpath.suffix.lower()
            if ext in MEDIA_EXTS:
                stat["media"] += 1
                dur = reader.duration(fpath)
                if dur is not None:
                    total_dur += dur
                    got_dur = True
            elif ext in IMAGE_EXTS:
                stat["images"] += 1
            else:
                stat["others"] += 1
    if got_dur:
        stat["duration"] = total_dur
    return stat


def topic_status(name, stat, published_names, finished_names):
    if stat["has_published_sub"] or name in published_names:
        return "已发布"
    if stat["has_finished_sub"] or name in finished_names:
        return "已成片未发布（存片）"
    if stat["media"] > 0 or stat["images"] > 0:
        return "有素材未剪"
    return "空文件夹"


def scan_library(root, reader):
    """一级文件夹=出镜人，二级=选题。根目录成片库/已发布不算出镜人。"""
    published_names, finished_names = collect_finished_names(root)
    rows, persons = [], []
    try:
        top = sorted(p for p in root.iterdir() if p.is_dir())
    except OSError as e:
        print(f"读不了素材库目录：{e}", file=sys.stderr)
        return rows, persons
    for person_dir in top:
        if person_dir.name in SKIP_DIRS or person_dir.name.startswith("."):
            continue
        if classify_folder(person_dir.name) is not None:
            continue
        persons.append(person_dir.name)
        try:
            topic_dirs = sorted(p for p in person_dir.iterdir() if p.is_dir())
        except OSError:
            topic_dirs = []
        for topic_dir in topic_dirs:
            if topic_dir.name in SKIP_DIRS or topic_dir.name.startswith("."):
                continue
            if classify_folder(topic_dir.name) is not None:
                continue
            stat = scan_topic(topic_dir, reader)
            rows.append({
                "person": person_dir.name, "topic": topic_dir.name,
                "status": topic_status(topic_dir.name, stat,
                                       published_names, finished_names),
                "media": stat["media"], "images": stat["images"],
                "others": stat["others"], "size": stat["size"],
                "duration": stat["duration"], "latest": stat["latest"],
                "path": str(topic_dir),
            })
    return rows, persons


def build_markdown(root, rows, persons, reader):
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    by_status = {}
    for r in rows:
        by_status.setdefault(r["status"], []).append(r)
    lines = ["# 素材库索引报告", "",
             f"- 素材库：`{root}`",
             f"- 生成时间：{now}",
             f"- 出镜人：{len(persons)} 位（{'、'.join(persons) if persons else '无'}）",
             f"- 选题：{len(rows)} 个，素材文件：{sum(r['media'] for r in rows)} 个，"
             f"总大小：{fmt_size(sum(r['size'] for r in rows))}"]
    if not reader.available:
        lines.append("- 提示：没检测到 ffprobe，时长为空。装 ffmpeg 后重跑可补上。")
    lines += ["", "## 状态总览", "", "| 状态 | 选题数 |", "| --- | ---: |"]
    for status in ("有素材未剪", "已成片未发布（存片）", "已发布", "空文件夹"):
        lines.append(f"| {status} | {len(by_status.get(status, []))} |")
    lines.append("")
    # 今日建议：存片先发，未剪按积压最久优先，积压超 7 天单独提醒
    unedited = sorted(by_status.get("有素材未剪", []),
                      key=lambda r: r["latest"] or 0)
    stock = by_status.get("已成片未发布（存片）", [])
    lines += ["## 今日建议", ""]
    if stock:
        lines.append(f"- 存片还有 {len(stock)} 条，优先排发布，别让成片积压。")
    if unedited:
        picks = "、".join(f"{r['person']} / {r['topic']}" for r in unedited[:3])
        lines.append(f"- 今天先剪积压最久的：{picks}。")
        stale = [r for r in unedited
                 if r["latest"] and time.time() - r["latest"] > 7 * 86400]
        if stale:
            lines.append(f"- 积压超过 7 天未剪：{len(stale)} 个选题，"
                         "再不剪素材时效就过了。")
    if not stock and not unedited:
        lines.append("- 没有存片也没有未剪选题，今天可以拍新素材。")
    lines.append("")
    for title, status in (("还没剪的选题（有素材未剪）", "有素材未剪"),
                          ("存片清单（已成片未发布）", "已成片未发布（存片）")):
        items = sorted(by_status.get(status, []), key=lambda r: -r["latest"])
        lines += [f"## {title}", ""]
        if not items:
            lines.append("无。")
        for r in items:
            lines.append(f"- {r['person']} / {r['topic']}：素材 {r['media']} 个，"
                         f"时长 {fmt_duration(r['duration'])}，"
                         f"最近更新 {fmt_time(r['latest'])}")
        lines.append("")
    lines += ["## 全部选题明细", "",
              "| 出镜人 | 选题 | 状态 | 素材 | 图片 | 其他 | 大小 | 时长 | 最近更新 |",
              "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- |"]
    for r in sorted(rows, key=lambda x: (x["person"], x["topic"])):
        lines.append(f"| {r['person']} | {r['topic']} | {r['status']} | {r['media']} | "
                     f"{r['images']} | {r['others']} | {fmt_size(r['size'])} | "
                     f"{fmt_duration(r['duration'])} | {fmt_time(r['latest'])} |")
    lines += ["", "---",
              "由素材库索引工具生成。整份发给 AI，可让它帮你排今天剪谁、剪几条。", ""]
    return "\n".join(lines)


def write_csv(path, rows):
    # utf-8-sig 带 BOM，Excel 打开中文不乱码
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["出镜人", "选题", "状态", "素材数", "图片数", "其他文件数",
                         "大小字节", "大小", "时长秒", "时长", "最近更新", "路径"])
        for r in sorted(rows, key=lambda x: (x["person"], x["topic"])):
            writer.writerow([r["person"], r["topic"], r["status"], r["media"],
                             r["images"], r["others"], r["size"],
                             fmt_size(r["size"]),
                             "" if r["duration"] is None else round(r["duration"], 1),
                             fmt_duration(r["duration"]), fmt_time(r["latest"]),
                             r["path"]])


def write_json(path, root, rows, persons):
    data = {
        "library": str(root),
        "generated_at": datetime.now().isoformat(timespec="minutes"),
        "persons": persons,
        "topics": [{
            "person": r["person"], "topic": r["topic"], "status": r["status"],
            "media": r["media"], "images": r["images"], "others": r["others"],
            "size_bytes": r["size"],
            "duration_seconds": (None if r["duration"] is None
                                 else round(r["duration"], 1)),
            "latest": fmt_time(r["latest"]) if r["latest"] else None,
            "path": r["path"],
        } for r in sorted(rows, key=lambda x: (x["person"], x["topic"]))],
    }
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2),
                          encoding="utf-8")


def cmd_scan(args):
    root = Path(args.library).expanduser()
    if not root.is_dir():
        print(f"素材库路径不存在或不是文件夹：{root}", file=sys.stderr)
        return 1
    reader = DurationReader(enabled=not args.no_duration)
    rows, persons = scan_library(root, reader)
    out_dir = Path(args.out).expanduser() if args.out else Path.cwd() / "素材索引输出"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    md_path = out_dir / f"素材库索引-{stamp}.md"
    csv_path = out_dir / f"素材库索引-{stamp}.csv"
    md_path.write_text(build_markdown(root, rows, persons, reader), encoding="utf-8")
    write_csv(csv_path, rows)
    json_path = None
    if args.json:
        json_path = out_dir / f"素材库索引-{stamp}.json"
        write_json(json_path, root, rows, persons)
    counts = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    print(f"扫描完成：{len(persons)} 位出镜人，{len(rows)} 个选题")
    for status in ("有素材未剪", "已成片未发布（存片）", "已发布", "空文件夹"):
        print(f"  {status}：{counts.get(status, 0)} 个")
    print(f"Markdown 报告：{md_path}")
    print(f"CSV 明细：{csv_path}")
    if json_path:
        print(f"JSON 明细：{json_path}")
    return 0



def clean_subtitle_text(text, width=14, keep_punct=False):
    """清洗 SRT/纯文本字幕：去序号、时间轴、标签，按单行 width 字分行。"""
    lines = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip()
        if not line or re.fullmatch(r"\d+", line) or "-->" in line:
            continue
        line = re.sub(r"<[^>]+>", "", line)
        line = re.sub(r"\{\\[^}]*\}", "", line)
        if line:
            lines.append(line)
    full = "".join(lines)
    if keep_punct:
        full = re.sub(r"\s+", " ", full)
    else:
        full = re.sub(r"[，。！？；：、,.!?;:…—·「」『』“”‘’（）()【】\[\]\"']", " ", full)
    tokens = [t for t in re.split(r"(\s+)", full) if t.strip()]
    out_lines, current = [], ""
    for token in tokens:
        while len(token) > width:
            room = width - len(current)
            if room <= 0:
                out_lines.append(current)
                current, room = "", width
            cut = token[:room]
            nxt = token[room:room + 1]
            if nxt.isascii() and nxt.isalnum() and cut[-1].isascii() and cut[-1].isalnum():
                space_at = cut.rfind(" ")
                if space_at > 0:
                    cut = cut[:space_at]
            current += cut
            token = token[len(cut):].lstrip()
            if len(current) >= width:
                out_lines.append(current.strip())
                current = ""
        if not token:
            continue
        joined = f"{current} {token}".strip() if current else token
        if len(joined) <= width:
            current = joined
        else:
            if current:
                out_lines.append(current)
            current = token
    if current.strip():
        out_lines.append(current.strip())
    return "\n".join(out_lines)


def cmd_subtitle(args):
    src = Path(args.file).expanduser()
    if not src.is_file():
        print(f"字幕文件不存在：{src}", file=sys.stderr)
        return 1
    text = None
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = src.read_text(encoding=enc)
            break
        except (UnicodeDecodeError, LookupError):
            continue
    if text is None:
        text = src.read_bytes().decode("utf-8", errors="replace")
    result = clean_subtitle_text(text, width=args.width, keep_punct=args.keep_punct)
    if args.out:
        Path(args.out).expanduser().write_text(result + "\n", encoding="utf-8")
        print(f"已写入：{args.out}（{len(result.splitlines())} 行）")
    else:
        print(result)
    return 0


def main(argv=None):
    ensure_utf8_stdout()
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("subtitle", "字幕"):
        parser = argparse.ArgumentParser(prog="tool.py subtitle", description="字幕分行清洗")
        parser.add_argument("file", help="SRT 或纯文本字幕文件")
        parser.add_argument("--width", type=int, default=14, help="单行最大字数，默认 14")
        parser.add_argument("--keep-punct", action="store_true", help="保留标点（默认去掉）")
        parser.add_argument("--out", help="输出到文件，不填则打印")
        return cmd_subtitle(parser.parse_args(argv[1:]))
    parser = argparse.ArgumentParser(prog="tool.py", description="素材库索引工具：扫描出镜人/选题，输出未剪、存片、已发布清单")
    parser.add_argument("library", nargs="?", help="素材库根目录路径")
    parser.add_argument("--out", help="报告输出目录，默认 ./素材索引输出")
    parser.add_argument("--no-duration", action="store_true", help="不读取视频时长，扫描更快")
    parser.add_argument("--json", action="store_true",
                        help="同时输出 JSON 明细，方便接 AI 或自己的脚本")
    args = parser.parse_args(argv)
    if not args.library:
        parser.print_help()
        print("\n示例：python tool.py D:\\素材库 --out D:\\日报")
        print("字幕清洗：python tool.py subtitle 字幕.srt")
        return 2
    return cmd_scan(args)


if __name__ == "__main__":
    sys.exit(main())
