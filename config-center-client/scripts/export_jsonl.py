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
SCOPE_PREFIX = b"Export scope "
SCOPE_FIELDS = ("app", "env", "key")
ERROR_LINES_TO_REPORT = 10


def read_scope(source):
    # The Java exporter announces its scope before reading configuration or processing batches.
    for line in source:
        if line.startswith(SCOPE_PREFIX):
            try:
                scope = json.loads(line[len(SCOPE_PREFIX):].decode("utf-8"))
            except (ValueError, RecursionError):
                return None
            if (isinstance(scope, dict) and scope.keys() == set(SCOPE_FIELDS)
                    and all(isinstance(value, str) for value in scope.values())):
                return {field: scope[field] for field in SCOPE_FIELDS}
            return None
        if line.startswith((RESULT_PREFIX, b"Export policy ")):
            break
    return None


def write_results(source, destination, diagnostics):
    count = 0
    errors = 0
    error_lines = []
    for line in source:
        if not line.startswith(RESULT_PREFIX):
            diagnostics.write(line)
            continue
        payload = line[len(RESULT_PREFIX):].rstrip(b"\r\n")
        result = json.loads(payload.decode("utf-8"))
        if not isinstance(result, dict):
            raise ValueError("Expected an export result object.")
        destination.write(payload + b"\n")
        count += 1
        if "error" in result:
            errors += 1
            if len(error_lines) < ERROR_LINES_TO_REPORT:
                error_lines.append(count)
    return count, errors, error_lines


def write_stderr(message):
    if sys.stderr is None:
        return
    try:
        print(message, file=sys.stderr, flush=True)
    except OSError:
        # Keep Python's shutdown flush from failing a second time on the unusable stream.
        sys.stderr = None


def report_summary(summary, log_path):
    # Reporting follows the publication decision and must preserve the export's exit status.
    try:
        with log_path.open("ab") as diagnostics:
            diagnostics.write((summary + "\n").encode("utf-8", errors="backslashreplace"))
    except OSError as error:
        summary += f"\nCould not append the export summary to {log_path} ({error.strerror or error})."
    write_stderr(summary)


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
    scope = None
    summary = f"Export summary: File delivery failed for {args.output}."
    try:
        with args.input.open("rb") as batches, args.log.open("ab") as diagnostics, \
                tempfile.TemporaryFile(dir=args.output.parent) as captured:
            result = subprocess.run(command, stdin=batches, stdout=captured, stderr=diagnostics, check=False)
            captured.seek(0)
            scope = read_scope(captured)
            captured.seek(0)
            if result.returncode:
                shutil.copyfileobj(captured, diagnostics)
                message = f"Exporter exited with status {result.returncode}. See {args.log}."
                diagnostics.write((message + "\n").encode("utf-8"))
                write_stderr(message)
                return result.returncode if result.returncode > 0 else 128 - result.returncode
            batches.seek(0)
            # Skip only a complete BOM. Java still treats an incomplete UTF-8 sequence as input.
            if batches.read(len(BOM_UTF8)) != BOM_UTF8:
                batches.seek(0)
            with io.TextIOWrapper(batches, encoding="utf-8", errors="replace") as lines:
                expected = sum(1 for _ in lines)
            with tempfile.NamedTemporaryFile(dir=args.output.parent, prefix=".export-", delete=False) as destination:
                staged = Path(destination.name)
                actual, errors, error_lines = write_results(captured, destination, diagnostics)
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
            write_stderr(message)
            with args.log.open("ab") as diagnostics:
                diagnostics.write((message + "\n").encode("utf-8"))
            return 1
        staged = None
        summary = (f"Export summary: Published {args.output}. Batch results: "
                   f"{actual - errors} succeeded, {errors} returned errors, {actual} total.")
        if error_lines:
            summary += " Errors on input lines " + ", ".join(map(str, error_lines))
            remaining_errors = errors - len(error_lines)
            if remaining_errors:
                summary += f", plus {remaining_errors} more in the results file"
            summary += "."
    except (OSError, ValueError) as error:
        write_stderr(f"Could not save export results: {error}")
        return 1
    finally:
        try:
            if staged is not None:
                staged.unlink(missing_ok=True)
        finally:
            if scope is not None:
                summary += " Selected scope: " + json.dumps(scope, ensure_ascii=False)
            report_summary(summary, args.log)
    return 0


if __name__ == "__main__":
    sys.exit(main())
