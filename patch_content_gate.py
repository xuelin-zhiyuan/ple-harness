#!/usr/bin/env python3
"""给 serve.py 加「内容质量门」：占位文件不算交付。

背景（2026-11-30 实测，3090Ti + GB10 协作）：
- 现有 `check_delivery()` 只判断 `output/` 目录里**有没有文件**，不看内容。
  模型写几个占位文件就能通过：
    design_basis.md  = "# Design Basis\\n\\nInitial draft.\\n\\n## Table 1\\n| | |\\n|---|---|"
    diaphragm_plan.dxf = "0\\nSECTION\\n0\\nENTITIES\\n0\\nENDSEC\\n0\\nEOF"
    calculations.pdf  = "%PDF-1.4 placeholder"
- 评分器给出 `valid: 0.0`（连结构都不合法）、`combined_score: 0.0`。
- 同一个模型、关掉 thinking 之后跑得又快又稳（28 步 / 82 秒 / 每次 1-3 秒），
  但「交了占位文件就算交付」让模型没有任何继续做事的动机。

解法：把「已交付」从「有文件」升级为「文件有实质内容」：
  - 至少一个文件达到 N 字节（默认 512，PLE_MIN_BYTES 可调）；
  - 文本类文件（.md/.txt/.csv/.json/.yaml）不能是纯占位
    （"initial draft" / "placeholder" / TODO / TBD / 空表格）。

实现用正则按行定位，不依赖精确的转义匹配。

用法：python3 patch_content_gate.py <serve.py 所在目录>
"""
import pathlib
import re
import sys


HELPER = '''  async def deliverable_has_content(self) -> bool:
    """Tells whether `output/` holds real content, not placeholders.

    A submission whose files are all empty templates scores zero: the grader
    cannot parse them. This checks that at least one file has substance, and
    that the text files are not pure placeholder text.
    """
    script = _CONTENT_GATE_SCRIPT
    try:
      out = await self.bash(script)
    except Exception:
      return True
    if "PLE_PLACEHOLDER" in (out or ""):
      return False
    if "PLE_EMPTY" in (out or ""):
      return False
    return True

'''

GATE_SCRIPT = '''

# Script for deliverable_has_content(): reports PLE_DELIVERED, PLE_PLACEHOLDER
# or PLE_EMPTY for the files under output/.
_CONTENT_GATE_SCRIPT = """python3 - <<'PY'
import os, re, sys
out = 'output'
MIN = int(os.environ.get('PLE_MIN_BYTES', '512'))
PLACEHOLDER = re.compile(
    r'(initial\\s+draft|placeholder|\\bTODO\\b|\\bTBD\\b|coming soon|'
    r'lorem ipsum|will be filled|filled in later)', re.I)
files = []
for dp, _, fns in os.walk(out):
    for n in fns:
        if n.startswith('.'):
            continue
        p = os.path.join(dp, n)
        try:
            files.append((p, os.path.getsize(p)))
        except OSError:
            pass
if not files:
    print('PLE_EMPTY')
    sys.exit(0)
solid = [p for p, s in files if s >= MIN]
textish = [p for p, s in files
           if p.lower().endswith(('.md', '.txt', '.csv', '.json', '.yaml',
                                 '.yml')) and s >= MIN]
if textish:
    emptyish = []
    for p in textish:
        try:
            body = open(p, encoding='utf-8', errors='replace').read()
        except OSError:
            continue
        lines = [l for l in body.splitlines()
                 if l.strip() and not l.strip().startswith('|')]
        if PLACEHOLDER.search(body) or not lines:
            emptyish.append(p)
    if len(emptyish) == len(textish) and not solid:
        print('PLE_PLACEHOLDER')
        sys.exit(0)
if solid:
    print('PLE_DELIVERED')
else:
    print('PLE_PLACEHOLDER')
PY"""
'''


def patch(src: str) -> str:
    # 1) insert the gate script as a module-level constant (before the first
    #    class or function definition)
    if "_CONTENT_GATE_SCRIPT" not in src:
        m = re.search(r"^(class |def |async def )", src, re.M)
        at = m.start() if m else 0
        src = src[:at] + GATE_SCRIPT.lstrip("\n") + "\n\n" + src[at:]

    # 2) insert the helper method right before check_delivery
    if "deliverable_has_content" not in src:
        m = re.search(r"^  async def check_delivery\(self\) -> None:", src, re.M)
        if not m:
            raise SystemExit("FAIL: check_delivery signature not found")
        src = src[:m.start()] + HELPER + src[m.start():]

    # 3) make the delivery check consult the content gate
    old = '''    if "PLE_DELIVERED" in (listing or ""):
      self._delivered = True
      return'''
    new = '''    if "PLE_DELIVERED" in (listing or ""):
      # files exist, but placeholders score zero: the grader cannot parse them
      if await self.deliverable_has_content():
        self._delivered = True
        return
      if getattr(self, "_placeholder_warned", False):
        return
      self._placeholder_warned = True
      self.messages.append({
          "role": "user",
          "content": (
              "REJECTED: the files in `output/` are PLACEHOLDERS (empty"
              " templates, \\"initial draft\\", \\"placeholder\\", TODO). A"
              " submission like that scores ZERO - the grader cannot parse"
              " it. Fill in the required files with real content computed"
              " from the project documents: actual numbers, actual rows,"
              " actual geometry. Do not create another file with a new name"
              " - FILL IN the existing ones."
          ),
      })
      await self.session.log(f"placeholder-nudge step={step}")
      return'''
    if old not in src:
        raise SystemExit("FAIL: delivery verdict block not found")
    src = src.replace(old, new, 1)
    return src


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: patch_content_gate.py <dir containing serve.py>", file=sys.stderr)
        return 2
    serve = pathlib.Path(sys.argv[1]) / "serve.py"
    src = serve.read_text()
    if "deliverable_has_content" in src:
        print("already patched: deliverable_has_content present")
        return 0
    serve.write_text(patch(src))
    print("patched:", serve)
    print("  content gate: placeholders no longer count as delivery")
    print("  tune with PLE_MIN_BYTES (default 512)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
