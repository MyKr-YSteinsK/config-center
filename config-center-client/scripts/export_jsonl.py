"""Save a completed config-center CLI export as UTF-8 JSON Lines."""

import argparse
from codecs import BOM_UTF8
from itertools import combinations
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


RESULT_PREFIX = b"Export result "


def write_results(source, destination, diagnostics):
    count = 0
    for line in source:
        if not line.startswith(RESULT_PREFIX):
            diagnostics.write(line)
            continue
        payload = line[len(RESULT_PREFIX):].rstrip(b"\r\n")
        if not isinstance(json.loads(payload.decode("utf-8")), dict):
            raise ValueError("Expected an export result object.")
        destination.write(payload + b"\n")
        count += 1
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="UTF-8 batch input")
    parser.add_argument("--output", required=True, type=Path, help="JSONL destination")
    parser.add_argument("--log", required=True, type=Path, help="diagnostics file to append to")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="Java exporter command after --")
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("Supply the Java exporter command after --.")
    for left, right in combinations((args.input, args.output, args.log), 2):
        if left.resolve() == right.resolve() or (left.exists() and right.exists() and left.samefile(right)):
            parser.error("Input, output and diagnostics must use distinct files.")

    staged = None
    try:
        with args.input.open("rb") as batches, args.log.open("ab") as diagnostics, \
                tempfile.TemporaryFile(dir=args.output.parent) as captured:
            result = subprocess.run(command, stdin=batches, stdout=captured, stderr=diagnostics, check=False)
            captured.seek(0)
            if result.returncode:
                shutil.copyfileobj(captured, diagnostics)
                message = f"Exporter exited with status {result.returncode}. See {args.log}."
                diagnostics.write((message + "\n").encode("utf-8"))
                print(message, file=sys.stderr)
                return result.returncode if result.returncode > 0 else 128 - result.returncode
            batches.seek(0)
            # Skip only a complete BOM. Java still treats an incomplete UTF-8 sequence as input.
            if batches.read(len(BOM_UTF8)) != BOM_UTF8:
                batches.seek(0)
            with io.TextIOWrapper(batches, encoding="utf-8", errors="replace") as lines:
                expected = sum(1 for _ in lines)
            with tempfile.NamedTemporaryFile(dir=args.output.parent, prefix=".export-", delete=False) as destination:
                staged = Path(destination.name)
                actual = write_results(captured, destination, diagnostics)
                if actual != expected:
                    message = f"Expected {expected} export results, received {actual}."
                    diagnostics.write((message + "\n").encode("utf-8"))
                    raise ValueError(message)
        try:
            staged.replace(args.output)
        except OSError as error:
            message = f"Could not replace results file {args.output} ({error.strerror or error})."
            if isinstance(error, PermissionError):
                message += " If another program is using the file, close it before retrying."
            print(message, file=sys.stderr)
            with args.log.open("ab") as diagnostics:
                diagnostics.write((message + "\n").encode("utf-8"))
            return 1
    except (OSError, ValueError) as error:
        print(f"Could not save export results: {error}", file=sys.stderr)
        return 1
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
