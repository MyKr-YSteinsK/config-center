"""Assemble the downloaded CI demos into a single interview bundle."""

import argparse
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

import verify_interview_evidence as checks


BUNDLE_README = """# config-center 面试演示合集

用文本编辑器打开下表中的文件。每个场景目录下的 `README.md` 有完整讲解顺序。

| 场景 | 先打开 | 接着核对 |
| --- | --- | --- |
| 导出中断与重跑 | [delivery.json](export-recovery-demo/delivery.json) | 用 `previous-results.jsonl` 对照两次中断时的文件指纹，再看 `recovered-results.jsonl` 中每批 3 条的结果。 |
| 保存回信丢失 | [http.json](write-reply-demo/http.json) | 在 `mysql.json` 对照第 5 版当前值、五条历史和两条回执。重试取回的是第 4 版。 |
| 分批开放与撤回 | [rollout-results.jsonl](flag-rollout-demo/rollout-results.jsonl) | 对照名单用户、桶 49 和桶 50 的输出，再用 `flag-history.json` 找到撤回记录。 |
| 部分进程被限流 | [recovery.log](watch-restart-demo/recovery.log) | 在 `result.json` 核对两次 429 对应的重启进程，再查看 `exports/` 下的五份新版结果。 |

## 离线核对

在解压后同时含有 `verify.py` 和 `manifest.json` 的目录打开终端，使用 Python 3.11 或更新版本运行。

```powershell
python -B verify.py
```

如果系统用 `python3` 启动 Python，就用它替换 `python`。文件核对通过后，工具会列出四个场景各自的 `PASS` 或 `FAIL`，并汇总结果。每个失败场景会点名首个错配。核对指定 CI 运行时，可在命令末尾加 `--commit` 和该次运行的完整提交 SHA。

| 工具提示 | 下一步 |
| --- | --- |
| `Missing file` 或 `Checksum mismatch` | 查看点名的文件，从同一份 ZIP 解压到新目录后重试。 |
| `Wrong source commit` | 对照 CI 运行页的完整提交 SHA 和 `manifest.json` 的 `sourceCommit`。 |
| 结果内容核对失败 | 打开点名的文件，按提示找到对应行、用户、版本或交付阶段。 |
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
