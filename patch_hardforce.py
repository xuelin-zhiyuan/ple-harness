#!/usr/bin/env python3
"""在 patch_harness.py 之上再加硬兜底：

软提示对 DS4.1 无效（实测第 25/45 步 nudge 后仍继续分析），
所以第 80 步还没交付时，直接把 tool_choice 锁成 write_file，
让它没得选。

用法：python3 patch_hardforce.py <harness_dir>
"""
import pathlib
import re
import sys

d = pathlib.Path(sys.argv[1])
serve = d / "serve.py"
src = serve.read_text()

# 1. run() 里让 tool_choice 可被强制 -----------------------------------------
OLD = "        reply = await self.complete(head=head)"
NEW = """        _tc = getattr(self, "_force_tool", None) or "auto"
        self._force_tool = None
        reply = await self.complete(head=head, tool_choice=_tc)"""
if "_force_tool" not in src:
    if OLD not in src:
        print("!! 找不到 complete() 调用点，硬兜底未生效")
    else:
        src = src.replace(OLD, NEW, 1)

# 2. 解析任务指令里的交付路径 -------------------------------------------------
HELPER = '''

DELIVERABLE_RE = re.compile(
    r"(/[^\\s`'\\"]*?(?:output|out)/[^\\s`'\\"]+?\\.(?:zip|md|csv|json|txt|xlsx|docx|pdf))"
)


def find_deliverable_path(instruction: str) -> str | None:
    """从任务指令里抠出交付文件路径。抠不到返回 None。"""
    m = DELIVERABLE_RE.search(instruction or "")
    return m.group(1) if m else None
'''

if "find_deliverable_path" not in src:
    marker = 'if __name__ == "__main__":'
    src = src.replace(marker, HELPER + "\n\n" + marker, 1)

# 3. check_delivery 加第 80 步硬锁 -------------------------------------------
OLD_TAIL = """    else:
      msg = (
          "URGENT: `output/` is still empty after 70 steps. Every remaining"
          " step must go into producing the deliverable. Do not run any more"
          " analysis scripts; write the file."
      )
    self.messages.append({"role": "user", "content": msg})
    await self.session.log(f"delivery-nudge step={step}")"""

NEW_TAIL = """    else:
      msg = (
          "URGENT: `output/` is still empty after 70 steps. Every remaining"
          " step must go into producing the deliverable. Do not run any more"
          " analysis scripts; write the file."
      )
    self.messages.append({"role": "user", "content": msg})
    await self.session.log(f"delivery-nudge step={step}")

  async def hardforce_delivery(self) -> None:
    \"\"\"第 80 步还没交付：锁死 tool_choice 为 write_file，不给它选。

    软提示推不动，只能让它没得选。内容可以是粗的，但文件必须在。
    \"\"\"
    if getattr(self, "_delivered", False) or getattr(self, "_hardforced", False):
      return
    if getattr(self, "_steps", 0) < 80:
      return
    try:
      listing = await self.bash(
          "ls -1 output 2>/dev/null | grep -v '^\\\\.keep$' | head -3"
      )
    except Exception:
      listing = ""
    if listing.strip():
      self._delivered = True
      return

    target = find_deliverable_path(self.session.instruction)
    if not target:
      return
    self._hardforced = True
    self._force_tool = {"type": "function", "function": {"name": "write_file"}}
    self.messages.append({
        "role": "user",
        "content": (
            f"You have spent 80 steps analysing and produced nothing. Tools are"
            f" now locked to write_file. Write the deliverable to `{target}`"
            f" RIGHT NOW using your current best numbers. Mark anything"
            f" unfinished as TODO inside the file. A file with gaps earns"
            f" partial credit; no file scores zero."
        ),
    })
    await self.session.log(f"hardforce write_file -> {target}")"""

if "hardforce_delivery" not in src:
    if OLD_TAIL in src:
        src = src.replace(OLD_TAIL, NEW_TAIL, 1)
    else:
        print("!! 找不到 nudge 尾部，硬锁未插入")

# 4. 循环里调用 hardforce ----------------------------------------------------
OLD_CALL = """      self._steps = getattr(self, "_steps", 0) + 1
      await self.check_delivery()"""
NEW_CALL = """      self._steps = getattr(self, "_steps", 0) + 1
      await self.check_delivery()
      await self.hardforce_delivery()"""
if "await self.hardforce_delivery()" not in src:
    if OLD_CALL in src:
        src = src.replace(OLD_CALL, NEW_CALL, 1)
    else:
        print("!! 找不到循环调用点")

serve.write_text(src)
print("hardforce patched")
