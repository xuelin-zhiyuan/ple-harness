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


HELPER = '''  async def thin_deliverables(self) -> list[str]:
    """Returns the names of `output/` files that are placeholders or empty.

    A submission whose files are all empty templates scores zero: the grader
    cannot parse them. Each file is judged on its own - a thin DXF (no
    geometry), a stub PDF (no page), a template markdown, or a file under the
    size floor all count as thin.
    """
    try:
      out = await self.bash(_CONTENT_GATE_SCRIPT)
    except Exception:
      return []
    thin: list[str] = []
    for line in (out or "").splitlines():
      line = line.strip()
      if line.startswith("PLE_THIN "):
        thin.append(line[len("PLE_THIN "):].strip())
      elif line.startswith("PLE_MISSING "):
        thin.append("MISSING " + line[len("PLE_MISSING "):].strip())
    return thin

  async def deliverable_has_content(self) -> bool:
    """Tells whether `output/` holds real content, not placeholders."""
    return not await self.thin_deliverables()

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

def zip_layout_is_wrong():
    # the grader reads the zip's top level: a deliverable nested under
    # filesystem/<task>/output/ is not found
    zips = [p for p, _ in files if p.lower().endswith('.zip')]
    for z in zips:
        try:
            import zipfile
            with zipfile.ZipFile(z) as zf:
                names = [n for n in zf.namelist() if not n.endswith('/')]
        except Exception:
            continue
        if names and all('/' in n for n in names):
            return True
    return False

if zip_layout_is_wrong():
    print('PLE_THIN submission.zip (files are nested one directory too deep)')
    print('PLE_PLACEHOLDER')
    sys.exit(0)

def dxf_is_thin_bytes(data):
    body = data.decode('ascii', 'replace')
    ents = 0
    lines = body.splitlines()
    for i in range(len(lines) - 1):
        if lines[i].strip() == '0' and lines[i + 1].strip() in (
                'LINE', 'LWPOLYLINE', 'POLYLINE', 'ARC', 'CIRCLE', 'TEXT',
                'MTEXT', 'INSERT', 'SOLID', 'HATCH', 'POINT'):
            ents += 1
    return ents < 3

def pdf_is_thin_bytes(data):
    return b'/Type /Page' not in data and b'/Type/Page' not in data

def text_is_thin_bytes(data):
    body = data.decode('utf-8', 'replace')
    lines = [l for l in body.splitlines()
             if l.strip() and not l.strip().startswith('|')]
    return bool(PLACEHOLDER.search(body)) or not lines

def dxf_is_thin(path):
    # a DXF with only HEADER/TEXT scaffolding has no geometry the grader can
    # check (G12_DXF wants real entities)
    try:
        return dxf_is_thin_bytes(open(path, 'rb').read())
    except OSError:
        return False

def pdf_is_thin(path):
    # a PDF with no page objects is a stub
    try:
        return pdf_is_thin_bytes(open(path, 'rb').read())
    except OSError:
        return False

def text_is_thin(path):
    try:
        return text_is_thin_bytes(open(path, 'rb').read())
    except OSError:
        return False

thin = []
solid = []
hard_thin = []
for p, s in files:
    low = p.lower()
    if low.endswith('.zip'):
        # the zip itself is the deliverable; judge what is inside it
        try:
            import zipfile
            with zipfile.ZipFile(p) as zf:
                for n in zf.namelist():
                    if n.endswith('/'):
                        continue
                    info = zf.getinfo(n)
                    nm = os.path.basename(n)
                    nlow = nm.lower()
                    if (info.file_size < MIN
                            and not nlow.endswith(('.dxf', '.pdf'))):
                        # DXF and PDF are compact: judge them by content
                        thin.append(nm)
                        hard_thin.append(nm)
                    elif nlow.endswith('.dxf') and dxf_is_thin_bytes(zf.read(n)):
                        thin.append(nm)
                        hard_thin.append(nm)
                    elif nlow.endswith('.pdf') and pdf_is_thin_bytes(zf.read(n)):
                        thin.append(nm)
                        hard_thin.append(nm)
                    elif (nlow.endswith(('.md', '.txt', '.csv', '.json',
                                         '.yaml', '.yml'))
                          and text_is_thin_bytes(zf.read(n))):
                        thin.append(nm)
                    else:
                        solid.append(nm)
        except Exception:
            thin.append(p)
        continue
    if s < MIN and not low.endswith(('.dxf', '.pdf')):
        thin.append(p)
        hard_thin.append(p)
        continue
    if low.endswith('.dxf') and dxf_is_thin(p):
        thin.append(p)
        hard_thin.append(p)
    elif low.endswith('.pdf') and pdf_is_thin(p):
        thin.append(p)
        hard_thin.append(p)
    elif (low.endswith(('.md', '.txt', '.csv', '.json', '.yaml', '.yml'))
          and text_is_thin(p)):
        thin.append(p)
    else:
        solid.append(p)

# STRICT (default on): every DXF/PDF must carry real content, because the
# grader checks geometry (G12_DXF) and page content (G13_PDF) file by file.
# A thin one there costs the whole task even when the spreadsheets are good.
STRICT = os.environ.get('PLE_STRICT', '1') not in ('0', 'false', 'no')

# Missing deliverables: the grader checks file by file, so a zip without
# CT_SCHEDULE_CUP.dxf loses that whole family even if design_basis.md is good.
# The required names come from the task statement (task.md), which sits next
# to output/ in the same container.
REQUIRED = []
if os.environ.get('PLE_CHECK_REQUIRED', '1') not in ('0', 'false', 'no'):
    import glob as _glob
    import re as _re
    cands = []
    # the agent's cwd is the task directory: task.md sits next to output/
    for pat in ('task.md', '../task.md', './task.md',
                '/filesystem/*/task.md', '/filesystem/*/*/task.md'):
        cands.extend(_glob.glob(pat))
    cands = sorted(set(cands))
    for c in cands:
        try:
            body = open(c, encoding='utf-8', errors='replace').read()
        except OSError:
            continue
        for m in _re.finditer(r'`([A-Za-z0-9_][A-Za-z0-9_.-]*'
                              r'[.][A-Za-z0-9]{1,6})`', body):
            nm = m.group(1)
            if '/' in nm or nm.lower() in ('task.md', 'instruction.md',
                                           'submission.zip'):
                continue
            REQUIRED.append(nm)
        if REQUIRED:
            break
    REQUIRED = sorted(set(REQUIRED))
    have = {os.path.basename(p).lower() for p, _ in files}
    # if a submission.zip is present, its contents are what the grader sees
    for z in [p for p, _ in files if p.lower().endswith('.zip')]:
        try:
            import zipfile
            with zipfile.ZipFile(z) as zf:
                have |= {os.path.basename(n).lower()
                         for n in zf.namelist() if not n.endswith('/')}
        except Exception:
            pass
    missing = []
    for nm in REQUIRED:
        lown = nm.lower()
        if lown in have:
            continue
        if '_P' in nm:
            stem, ext = nm.rsplit('_P', 1)
            if any(h.startswith(stem.lower()) and h.endswith(ext.lower())
                   for h in have):
                continue
            missing.append(stem + '*' + ext + ' (one per unit)')
        else:
            missing.append(nm)
    for nm in missing:
        print('PLE_MISSING ' + nm)
    if missing:
        print('PLE_PLACEHOLDER')
        sys.exit(0)

for p in thin:
    print('PLE_THIN ' + p)
if STRICT and hard_thin:
    print('PLE_PLACEHOLDER')
    sys.exit(0)
if thin and not solid:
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
      thin = await self.thin_deliverables()
      if not thin:
        self._delivered = True
        return
      if getattr(self, "_placeholder_warned", False):
        return
      self._placeholder_warned = True
      names = ", ".join(thin[:10])
      missing = [t for t in thin if t.startswith("MISSING ")]
      thin_only = [t for t in thin if not t.startswith("MISSING ")]
      parts = []
      if missing:
        parts.append(
            "MISSING required deliverables: " + ", ".join(
                m[len("MISSING "):] for m in missing)
            + ". The task statement lists these by name; the grader reads"
            " each one, so a deliverable set without them scores ZERO."
        )
      if thin_only:
        parts.append(
            "PLACEHOLDER or EMPTY files: " + ", ".join(thin_only)
            + ". An empty DXF has no geometry, a stub PDF has no page, a"
            " template markdown has no content - the grader cannot read"
            " those either."
        )
      self.messages.append({
          "role": "user",
          "content": (
              "REJECTED: your deliverable set is incomplete. "
              + " ".join(parts)
              + " Fill in every required file with real content computed"
              " from the project documents: actual numbers, actual rows,"
              " actual geometry. Do not create another file with a new name"
              " - FILL IN the existing ones, and copy any template the task"
              " provides before filling it."
          ),
      })
      await self.session.log(f"placeholder-nudge step={step} files={len(thin)}")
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
