"""Assemble the downloaded CI demos into a single interview bundle."""

import argparse
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

import verify_interview_evidence as checks


BUNDLE_README = """# config-center 面试演示合集

| 想讲的问题 | 打开哪个目录 | 可以核对什么 |
| --- | --- | --- |
| 导出中断后，旧文件会怎样 | `export-recovery-demo/` | 对照恢复前后每批 2 条和 3 条的结果。 |
| 保存成功却丢了回信，重试会再写一次吗 | `write-reply-demo/` | 原编号取回第 4 版回执，MySQL 仍是第 5 版。 |
| 一个功能怎样分批开启并撤回 | `flag-rollout-demo/` | 对照三个用户的导出结果以及开关历史。 |
| 部分进程被限流后怎样恢复 | `watch-restart-demo/` | 对照两个重启进程及按新版生成的五份文件。 |

每个目录内的 `README.md` 给出讲解顺序。用文本编辑器就能查看文件。

## 离线核对

打开根目录的 `manifest.json`，其中列出了提交、两个 JAR 的指纹和各文件的 SHA-256。
可用 Python 3.11 或更新版本在解压目录核对文件完整性和构建是否一致。

```powershell
python -B verify.py
```

看到 `PASS` 表示四个场景的提交和构建指纹一致，文件与清单相符。
导出中断场景会对照三批输入、两份结果、配置历史和 `delivery.json`。两次中断时目标文件的指纹应与旧文件相同，重跑后的指纹应与恢复文件相同。
离线工具还逐行核对限流恢复场景的导出版本、三批条数、ID 顺序，以及 `result.json`、`requests.json` 与 `recovery.log` 中的两条 429 追踪号。
写入回执场景会对照原结果、重放响应和 MySQL 快照，确认重放拿到第 4 版，当前值是第 5 版，前后的历史、进度与回执相同。
灰度场景会重算用户分桶，对照开关历史、HTTP 评估和十二批导出。名单仅在开关启用时生效，50% 开放覆盖桶 49，撤回后各批恢复到十条。
要对照 GitHub 上的某次验收，可再加 `--commit` 和该次运行页显示的完整提交 SHA。
"""


def assemble(source, destination, commit):
    if destination.exists():
        raise ValueError(f"Bundle path already exists at {destination}.")
    with TemporaryDirectory(dir=destination.parent, prefix=".interview-demos-") as temp:
        staging = Path(temp) / "bundle"
        staging.mkdir()
        for name in checks.DEMO_FILES:
            target = staging / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(checks.required_file(source, name), target)
        jar_hashes = checks.demo_jar_hashes(staging, commit)
        (staging / "README.md").write_text(BUNDLE_README, encoding="utf-8")
        shutil.copyfile(checks.__file__, staging / "verify.py")
        manifest = {"sourceCommit": commit, "jarSha256": jar_hashes, "files": checks.file_checksums(staging)}
        (staging / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        staging.rename(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path, help="directory containing the downloaded demos")
    parser.add_argument("--output", required=True, type=Path, help="new directory for the assembled bundle")
    parser.add_argument("--commit", required=True, help="full commit SHA from the CI run")
    args = parser.parse_args()
    try:
        assemble(args.source, args.output, args.commit)
    except (OSError, ValueError) as error:
        raise SystemExit(f"Could not assemble interview evidence. {error}") from None
    print(f"Interview evidence assembled in {args.output}.")


if __name__ == "__main__":
    main()
