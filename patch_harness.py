#!/usr/bin/env python3
"""给 local-model harness 打两个补丁：

1. 挂载确定性 solver 工具（模型无关的自查层）
2. 早交付强制（没文件 = 0 分，所以必须逼它先交一个粗糙版本）

用法：python3 patch_harness.py <harness_dir>
"""
import pathlib
import re
import sys

d = pathlib.Path(sys.argv[1])
serve = d / "serve.py"
src = serve.read_text()

# ---------------------------------------------------------------- 1. import
# 必须放在 from __future__ 之后，否则 SyntaxError
if "import solvers" not in src:
    m = re.search(r"^from __future__ import .*\n", src, re.M)
    at = m.end() if m else 0
    src = src[:at] + "import pathlib\nimport solvers\n" + src[at:]

# ---------------------------------------------------------------- 2. 工具定义
TOOL_BLOCK = '''
SOLVER_TOOLS = [
    tool(
        "verify_structure",
        "Deterministic AISC 360-16 LRFD check of a simply supported wide-flange"
        " beam: flexure (with lateral-torsional buckling), shear, and live-load"
        " deflection. Inputs in US units (ft, klf, in). Returns demand/capacity"
        " ratios; ratio > 1 means the design FAILS.",
        ["span_ft", "w_dead_klf", "w_live_klf", "section"],
        span_ft={"type": "number", "description": "span, ft"},
        w_dead_klf={"type": "number", "description": "dead load, kip/ft"},
        w_live_klf={"type": "number", "description": "live load, kip/ft"},
        section={
            "type": "object",
            "description": (
                "wide-flange props in inches: d_in, tw_in, bf_in, tf_in,"
                " Zx_in3, Sx_in3, Ix_in4, Iy_in4, J_in4, ho_in"
            ),
        },
        Lb_ft={"type": "number", "description": "unbraced length, ft (default: span)"},
        Cb={"type": "number", "description": "lateral-torsional buckling modifier (default 1.0)"},
    ),
    tool(
        "verify_feeder",
        "Deterministic NEC 2023 feeder check: ampacity (125% continuous load,"
        " 75C copper, temperature and bundle correction) and voltage drop from"
        " conductor R and X. Returns ratios; ratio > 1 means the design FAILS.",
        ["load_kva", "voltage_ll", "length_ft", "gauge"],
        load_kva={"type": "number"},
        voltage_ll={"type": "number", "description": "line-to-line volts"},
        length_ft={"type": "number", "description": "one-way run, ft"},
        gauge={"type": "string", "description": "AWG/kcmil: 14..1000, 1/0, 2/0, 3/0, 4/0"},
        power_factor={"type": "number"},
        ambient_c={"type": "number"},
        conductors_in_conduit={"type": "integer"},
        vd_limit_pct={"type": "number", "description": "default 3.0"},
    ),
    tool(
        "verify_loop",
        "Deterministic hydronic loop check: flow velocity against a min/max"
        " band, plus Darcy-Weisbach head loss, pump kW and 25-year life-cycle"
        " cost. Use it to compare pipe sizes.",
        ["flow_gpm", "length_ft", "pipe_id_in"],
        flow_gpm={"type": "number"},
        length_ft={"type": "number"},
        pipe_id_in={"type": "number", "description": "pipe inside diameter, in"},
        roughness_in={"type": "number", "description": "default 0.00015 (steel)"},
        water_temp_f={"type": "number", "description": "default 60"},
        op_hours_yr={"type": "number"},
        capital_cost={"type": "number"},
    ),
    tool(
        "verify_earthwork",
        "Deterministic earthwork balance check: net fill after shrinkage"
        " against cut volume, as a percentage mismatch.",
        ["cut_cy", "fill_cy"],
        cut_cy={"type": "number", "description": "cut volume, cubic yards"},
        fill_cy={"type": "number", "description": "fill volume, cubic yards"},
        shrink_factor={"type": "number", "description": "default 0.88"},
        max_mismatch_pct={"type": "number", "description": "default 5.0"},
    ),
    tool(
        "scan_docs",
        "Scan the task's documents for superseded / void / addendum markers."
        " Call it FIRST: projects ship obsolete revisions, and reading the wrong"
        " one is the most common way a run fails the hard gate.",
        ["paths"],
        paths={"type": "array", "items": {"type": "string"},
               "description": "document paths to scan"},
    ),
    tool(
        "unit_check",
        "Flag likely unit errors: pass the same physical quantity as it appears"
        " in several places and it reports order-of-magnitude disagreements.",
        ["pairs"],
        pairs={"type": "array", "description": "[label, value, unit] triples"},
    ),
]
'''

if "SOLVER_TOOLS" not in src:
    src = src.replace("\nMCP_TOOLS = [", TOOL_BLOCK + "\nMCP_TOOLS = [", 1)

# ---------------------------------------------------------------- 3. 工具分发
DISPATCH_OLD = '''      handler = {
          "bash": self.bash,
          "read_file": self.read_file,
          "write_file": self.write_file,
          "edit_file": self.edit_file,
      }.get(name)'''
DISPATCH_NEW = '''      if name in SOLVER_HANDLERS:
        return clip(SOLVER_HANDLERS[name](args))
      handler = {
          "bash": self.bash,
          "read_file": self.read_file,
          "write_file": self.write_file,
          "edit_file": self.edit_file,
      }.get(name)'''
if "SOLVER_HANDLERS" not in src:
    src = src.replace(DISPATCH_OLD, DISPATCH_NEW, 1)

# 同步的 solver 实现（在 harness 进程内算，不经容器）
HANDLERS = '''

# ---------------------------------------------------------------- solver 层
def _v_structure(args):
    sec = solvers.WideFlange("given", **{k: float(v) for k, v in args["section"].items()})
    s = solvers.StructuralBeamSolver()
    v = s.evaluate(
        sec,
        float(args["span_ft"]),
        float(args["w_dead_klf"]),
        float(args["w_live_klf"]),
        Lb_ft=args.get("Lb_ft"),
        Cb=float(args.get("Cb", 1.0)),
    )
    return json.dumps(v.as_dict(), indent=2)


def _v_feeder(args):
    s = solvers.ElectricalFeederSolver()
    v = s.evaluate(
        float(args["load_kva"]), float(args["voltage_ll"]),
        float(args["length_ft"]), str(args["gauge"]),
        float(args.get("power_factor", 0.90)),
        float(args.get("ambient_c", 30.0)),
        int(args.get("conductors_in_conduit", 3)),
        float(args.get("vd_limit_pct", 3.0)),
    )
    return json.dumps(v.as_dict(), indent=2)


def _v_loop(args):
    s = solvers.MechanicalHydraulicSolver()
    v = s.evaluate_loop(
        float(args["flow_gpm"]), float(args["length_ft"]),
        float(args["pipe_id_in"]),
        roughness_in=float(args.get("roughness_in", 0.00015)),
        water_temp_f=float(args.get("water_temp_f", 60.0)),
        op_hours_yr=float(args.get("op_hours_yr", 6000.0)),
        capital_cost=float(args.get("capital_cost", 45000.0)),
    )
    cost = s.lifecycle_cost(
        flow_gpm=float(args["flow_gpm"]), length_ft=float(args["length_ft"]),
        pipe_id_in=float(args["pipe_id_in"]),
        roughness_in=float(args.get("roughness_in", 0.00015)),
        water_temp_f=float(args.get("water_temp_f", 60.0)),
        op_hours_yr=float(args.get("op_hours_yr", 6000.0)),
        capital_cost=float(args.get("capital_cost", 45000.0)),
    )
    return json.dumps({"checks": v.as_dict(), "cost": cost}, indent=2)


def _v_earth(args):
    s = solvers.CivilEarthworkSolver()
    v = s.evaluate_balance(
        float(args["cut_cy"]), float(args["fill_cy"]),
        float(args.get("shrink_factor", 0.88)),
        float(args.get("max_mismatch_pct", 5.0)),
    )
    return json.dumps(v.as_dict(), indent=2)


def _v_docs(args):
    files = {}
    for p in args.get("paths", [])[:40]:
        try:
            files[p] = pathlib.Path(p).read_text(errors="ignore")
        except OSError:
            files[p] = ""
    return json.dumps(solvers.scan_document_authority(files), indent=2, default=str)


def _v_units(args):
    pairs = [(str(a), float(b), str(c)) for a, b, c in args.get("pairs", [])]
    return json.dumps(solvers.check_units_consistent(pairs), indent=2)


SOLVER_HANDLERS = {
    "verify_structure": _v_structure,
    "verify_feeder": _v_feeder,
    "verify_loop": _v_loop,
    "verify_earthwork": _v_earth,
    "scan_docs": _v_docs,
    "unit_check": _v_units,
}
'''

if "SOLVER_HANDLERS = {" not in src:
    # 必须插在入口点之前：__main__ 里会 asyncio.run()，之后定义的名字
    # 在服务运行期间还不存在
    marker = 'if __name__ == "__main__":'
    if marker in src:
        src = src.replace(marker, HANDLERS + "\n\n" + marker, 1)
    else:
        src = src.rstrip() + "\n" + HANDLERS
    # 需要 pathlib
    if "import pathlib" not in src:
        src = src.replace("import solvers\n", "import pathlib\nimport solvers\n", 1)

# ---------------------------------------------------------------- 4. 早交付强制
NUDGE = '''
  async def check_delivery(self) -> None:
    """逼出早交付：任务指令明说没有文件就是 0 分。

    在第 25 / 45 / 70 步检查 output/ 是否为空，空就注入提示。
    """
    if getattr(self, "_delivered", False):
      return
    step = getattr(self, "_steps", 0)
    if step not in (25, 45, 70):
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
    if step == 25:
      msg = (
          "STOP ANALYSING. `output/` is still empty after 25 steps. Write a"
          " COMPLETE but rough deliverable file now, using your current best"
          " numbers. You can refine it afterwards; a run that ends with no file"
          " scores ZERO."
      )
    elif step == 45:
      msg = (
          "`output/` is STILL empty after 45 steps. This is now the highest"
          " priority: write the deliverable immediately, even if several items"
          " are marked TODO or left approximate. Partial credit beats zero."
      )
    else:
      msg = (
          "URGENT: `output/` is still empty after 70 steps. Every remaining"
          " step must go into producing the deliverable. Do not run any more"
          " analysis scripts; write the file."
      )
    self.messages.append({"role": "user", "content": msg})
    await self.session.log(f"delivery-nudge step={step}")
'''

if "check_delivery" not in src:
    src = src.replace("  async def finish(self, why: str) -> str:",
                      NUDGE + "\n  async def finish(self, why: str) -> str:", 1)
    # 在循环末尾调用
    hook = '''      if self.prompt_tokens > self.compact_at():
        await self.compact()'''
    new_hook = '''      self._steps = getattr(self, "_steps", 0) + 1
      await self.check_delivery()
      if self.prompt_tokens > self.compact_at():
        await self.compact()'''
    if hook in src:
        src = src.replace(hook, new_hook, 1)

# ---------------------------------------------------------------- 5. 工具注册
if "SOLVER_TOOLS" in src and "TOOLS + SOLVER_TOOLS" not in src:
    src = src.replace("MCP_TOOLS = [", "TOOLS = TOOLS + SOLVER_TOOLS\nMCP_TOOLS = [", 1)

serve.write_text(src)
print("patched serve.py")

# submission.yaml
y = d / "submission.yaml"
if y.exists():
    t = y.read_text()
    if "MAX_OUTPUT_TOKENS" not in t:
        t = t.rstrip() + '\nenv:\n  MAX_OUTPUT_TOKENS: "16000"\n  COMPACT_AT_TOKENS: "90000"\n'
        y.write_text(t)
print("submission.yaml ok")
