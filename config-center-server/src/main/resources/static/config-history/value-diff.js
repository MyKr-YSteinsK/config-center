"use strict";

const maxValueLines = 2000;
const lineEndings = { "\r\n": "CRLF", "\n": "LF", "\r": "CR", "": "无换行" };

function splitValueLines(value) {
  return value.match(/[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+$/g) ?? [];
}

function changedValueLines(previous, current) {
  const before = splitValueLines(previous);
  const after = splitValueLines(current);
  // The value column holds 2000 characters. Bound the table even for malformed responses.
  if (before.length > maxValueLines || after.length > maxValueLines) return null;

  // The table stores the longest common subsequence length for each pair of suffixes.
  const stride = after.length + 1;
  const common = new Uint16Array((before.length + 1) * stride);
  for (let oldIndex = before.length - 1; oldIndex >= 0; oldIndex--) {
    for (let newIndex = after.length - 1; newIndex >= 0; newIndex--) {
      const here = oldIndex * stride + newIndex;
      common[here] = before[oldIndex] === after[newIndex]
        ? 1 + common[here + stride + 1]
        : Math.max(common[here + stride], common[here + 1]);
    }
  }

  const changes = [];
  let oldIndex = 0;
  let newIndex = 0;
  while (oldIndex < before.length || newIndex < after.length) {
    const here = oldIndex * stride + newIndex;
    if (oldIndex < before.length && newIndex < after.length && before[oldIndex] === after[newIndex]) {
      oldIndex++;
      newIndex++;
    } else if (newIndex === after.length ||
        (oldIndex < before.length && common[here + stride] >= common[here + 1])) {
      changes.push(changedLine("removed", oldIndex + 1, before[oldIndex]));
      oldIndex++;
    } else {
      changes.push(changedLine("added", newIndex + 1, after[newIndex]));
      newIndex++;
    }
  }
  return changes;
}

function changedLine(type, number, line) {
  const newline = line.match(/(?:\r\n|\r|\n)$/)?.[0] ?? "";
  return {
    type,
    number,
    text: line.slice(0, line.length - newline.length),
    ending: lineEndings[newline],
  };
}
