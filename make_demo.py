#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
生成一个假的示例素材库，用来测试 tool.py。

用法：
    python make_demo.py              # 在当前目录生成「示例素材库」
    python make_demo.py D:\\测试库    # 生成到指定位置

结构模拟真实剪辑工作流：出镜人 / 选题素材，成片进成片库，发布后进已发布。
如果装了 ffmpeg，会生成能读出时长的真实小视频；没装则生成空文件占位
（tool.py 读不到时长会自动跳过，不报错）。
"""

import shutil
import subprocess
import sys
from pathlib import Path

# (出镜人, 选题, 素材条数, 每条秒数)
TOPICS = [
    ("凤姐", "秋冬新款探店", 5, 12),
    ("凤姐", "面料怎么选", 3, 20),
    ("凤姐", "周年庆预告", 4, 8),      # 已成片未发布（存片）
    ("凤姐", "老顾客访谈", 6, 30),    # 已发布
    ("秋霞", "新中式穿搭", 4, 15),
    ("秋霞", "空选题占位", 0, 0),     # 空文件夹
    ("小凤", "门店日常花絮", 3, 10),
]
FINISHED = ["周年庆预告"]   # 成片库里有的选题
PUBLISHED = ["老顾客访谈"]  # 已发布里有的选题


def make_video(path, seconds):
    """优先用 ffmpeg 生成真实小视频；没有 ffmpeg 就写占位字节。"""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg and seconds > 0:
        try:
            subprocess.run(
                [ffmpeg, "-y", "-v", "error", "-f", "lavfi",
                 "-i", f"color=c=black:s=320x240:r=10:d={seconds}",
                 "-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo:d={seconds}",
                 "-shortest", str(path)],
                check=True, timeout=30, capture_output=True,
            )
            return
        except Exception:
            pass
    path.write_bytes(b"\x00" * 1024)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd() / "示例素材库"
    root.mkdir(parents=True, exist_ok=True)

    for person, topic, count, seconds in TOPICS:
        topic_dir = root / person / topic
        topic_dir.mkdir(parents=True, exist_ok=True)
        for i in range(1, count + 1):
            make_video(topic_dir / f"分镜{i:02d}.mp4", seconds)
        if count:
            # 混入图片和其他文件，验证混合类型不报错
            (topic_dir / "封面参考.jpg").write_bytes(b"\xff\xd8\xff" + b"\x00" * 512)
            (topic_dir / "选题说明.txt").write_text(
                f"{topic} 拍摄要点记录\n", encoding="utf-8")

    finished_dir = root / "成片库"
    finished_dir.mkdir(exist_ok=True)
    for name in FINISHED:
        make_video(finished_dir / f"{name}.mp4", 45)

    published_dir = root / "已发布"
    published_dir.mkdir(exist_ok=True)
    for name in PUBLISHED:
        make_video(published_dir / f"{name}.mp4", 60)

    print(f"示例素材库已生成：{root}")
    print(f"接着跑：python tool.py \"{root}\"")


if __name__ == "__main__":
    main()
