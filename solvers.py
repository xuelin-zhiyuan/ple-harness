"""确定性工程校核模块 —— 与模型无关的硬门自查层。

设计原则
--------
1. **单位显式**：所有变量名带单位后缀，不做隐式换算。输入错单位会立刻报错。
2. **纯 stdlib**：不依赖 numpy，能在任何容器里跑。
3. **返回结构化结果**：每项给出 ratio（需求/能力）和 pass 标志，方便 agent 定位。
4. **这是自查，不是评分器**：真实硬约束在任务的 tests/ 里，harness 无权读。
   本模块基于工程规范推断"什么样算合规"，用来帮 agent 避免常见违规。

参考规范
--------
- ASCE 7-16  荷载组合
- AISC 360-16 F2 受弯构件（含 LTB）
- NEC 2023   载流量、电压降
- ASHRAE     管道水力、生命周期成本
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

# --------------------------------------------------------------------------
# 单位与常数
# --------------------------------------------------------------------------

FT_PER_IN = 1.0 / 12.0
G_FPS2 = 32.174          # 重力加速度 ft/s²
WATER_LB_PER_GAL = 8.34  # 水重度 lb/gal
HP_PER_FTLB_S = 1.0 / 550.0
KW_PER_HP = 0.7457

# 水的运动粘度 ν (ft²/s)，按华氏温度
_WATER_NU_FT2_S = {
    40: 1.66e-5, 50: 1.41e-5, 60: 1.22e-5, 70: 1.06e-5,
    80: 0.93e-5, 90: 0.82e-5, 100: 0.74e-5, 120: 0.61e-5,
    140: 0.51e-5, 160: 0.44e-5, 180: 0.39e-5, 200: 0.34e-5,
}


def water_nu_ft2_s(temp_f: float) -> float:
    """水的运动粘度，按温度线性插值。原实现固定 1e-5，冷热水差 2 倍。"""
    ks = sorted(_WATER_NU_FT2_S)
    if temp_f <= ks[0]:
        return _WATER_NU_FT2_S[ks[0]]
    if temp_f >= ks[-1]:
        return _WATER_NU_FT2_S[ks[-1]]
    for a, b in zip(ks, ks[1:]):
        if a <= temp_f <= b:
            t = (temp_f - a) / (b - a)
            return _WATER_NU_FT2_S[a] + t * (_WATER_NU_FT2_S[b] - _WATER_NU_FT2_S[a])
    return 1.0e-5


@dataclass
class Check:
    """单项校核结果。ratio <= 1.0 即通过。"""
    name: str
    demand: float
    capacity: float
    ratio: float
    passed: bool
    unit: str = ""
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "demand": round(self.demand, 4),
            "capacity": round(self.capacity, 4),
            "ratio": round(self.ratio, 4),
            "passed": self.passed,
            "unit": self.unit,
            "note": self.note,
        }


@dataclass
class Verdict:
    """一组校核的汇总。all_pass 等价于 G=1 的自查近似。"""
    checks: list[Check] = field(default_factory=list)

    def add(self, c: Check) -> None:
        self.checks.append(c)

    @property
    def all_pass(self) -> bool:
        return all(c.passed for c in self.checks) if self.checks else False

    @property
    def max_ratio(self) -> float:
        return max((c.ratio for c in self.checks), default=0.0)

    @property
    def failures(self) -> list[Check]:
        return [c for c in self.checks if not c.passed]

    def as_dict(self) -> dict[str, Any]:
        return {
            "all_pass": self.all_pass,
            "max_ratio": round(self.max_ratio, 4),
            "checks": [c.as_dict() for c in self.checks],
            "failures": [c.name for c in self.failures],
        }


# --------------------------------------------------------------------------
# 钢结构 —— AISC 360-16 F2（含侧向扭转屈曲）
# --------------------------------------------------------------------------

@dataclass
class WideFlange:
    """宽翼缘截面属性。全部用 in 单位。"""
    name: str
    d_in: float        # 总高
    tw_in: float       # 腹板厚
    bf_in: float       # 翼缘宽
    tf_in: float       # 翼缘厚
    Zx_in3: float      # 塑性截面模量
    Sx_in3: float      # 弹性截面模量
    Ix_in4: float
    Iy_in4: float
    J_in4: float       # 扭转常数
    ho_in: float       # 翼缘形心间距

    @property
    def ry_in(self) -> float:
        return math.sqrt(self.Iy_in4 / (2.0 * self.bf_in * self.tf_in))

    @property
    def rts_in(self) -> float:
        """AISC 360-16 定义 rts² = √(Iy·Cw)/Sx，工程近似用 0.5·bf 起步。"""
        cw = self.Iy_in4 * self.ho_in ** 2 / 4.0
        return math.sqrt(math.sqrt(self.Iy_in4 * cw) / self.Sx_in3)

    @property
    def c_coef(self) -> float:
        """AISC F2-8b 的 c，对 I 形截面等于 1.0（双轴对称）。"""
        return 1.0


class StructuralBeamSolver:
    """简支梁 LRFD 校核：抗弯（含 LTB）、抗剪、挠度。

    原公开实现只用 φMn = 0.9·Fy·Zx，忽略了侧向无支撑长度。
    跨越大或翼缘窄时这会显著高估承载力，因此这里补上 AISC F2 的 LTB 分支。
    """

    def __init__(self, Fy_ksi: float = 50.0, E_ksi: float = 29000.0):
        self.Fy = Fy_ksi
        self.E = E_ksi
        self.phi_b = 0.90
        self.phi_v = 0.90

    # --- F2 各分支 ---------------------------------------------------------
    def _Lp_in(self, sec: WideFlange) -> float:
        return 1.76 * sec.ry_in * math.sqrt(self.E / self.Fy)

    def _Lr_in(self, sec: WideFlange) -> float:
        arg = sec.J_in4 * sec.c_coef / (sec.Sx_in3 * sec.ho_in)
        inner = math.sqrt(arg ** 2 + 6.76 * (0.7 * self.Fy / self.E) ** 2)
        return 1.95 * sec.rts_in * (self.E / (0.7 * self.Fy)) * math.sqrt(arg + inner)

    def _Mn_ltb_kip_in(self, sec: WideFlange, Lb_in: float, Cb: float = 1.0) -> tuple[float, str]:
        """返回 (Mn, 分支说明)。未给 Cb 时取保守值 1.0。"""
        Mp = self.Fy * sec.Zx_in3
        Lp = self._Lp_in(sec)
        Lr = self._Lr_in(sec)

        if Lb_in <= Lp:
            return Mp, f"Lb={Lb_in:.0f}≤Lp={Lp:.0f} 塑性段"
        if Lb_in <= Lr:
            Mn = Cb * (Mp - (Mp - 0.7 * self.Fy * sec.Sx_in3)
                       * (Lb_in - Lp) / (Lr - Lp))
            return min(Mn, Mp), f"Lp<Lb={Lb_in:.0f}≤Lr={Lr:.0f} 非弹性LTB"
        rts = sec.rts_in
        Fcr = (Cb * math.pi ** 2 * self.E / (Lb_in / rts) ** 2
               * math.sqrt(1.0 + 0.078 * sec.J_in4 * sec.c_coef
                           / (sec.Sx_in3 * sec.ho_in) * (Lb_in / rts) ** 2))
        return min(Fcr * sec.Sx_in3, Mp), f"Lb={Lb_in:.0f}>Lr={Lr:.0f} 弹性LTB"

    # --- 主入口 -----------------------------------------------------------
    def evaluate(self, sec: WideFlange, span_ft: float,
                 w_dead_klf: float, w_live_klf: float,
                 Lb_ft: float | None = None, Cb: float = 1.0) -> Verdict:
        """LRFD 组合 1.2D+1.6L，校核弯矩/剪力/活载挠度。

        Lb_ft 为侧向无支撑长度，None 表示取跨中全长（保守）。
        """
        Lb_ft = span_ft if Lb_ft is None else Lb_ft
        L_in = span_ft * 12.0

        w_u = 1.2 * w_dead_klf + 1.6 * w_live_klf          # kip/ft

        # 抗弯
        Mu = w_u * span_ft ** 2 / 8.0 * 12.0               # kip-in
        Mn, branch = self._Mn_ltb_kip_in(sec, Lb_ft * 12.0, Cb)
        phi_Mn = self.phi_b * Mn
        # 抗剪
        Vu = w_u * span_ft / 2.0                            # kip
        Aw = sec.d_in * sec.tw_in
        h_over_tw = (sec.d_in - 2 * sec.tf_in) / sec.tw_in
        Cv = 1.0 if h_over_tw <= 2.24 * math.sqrt(self.E / self.Fy) else 0.9
        phi_Vn = self.phi_v * 0.6 * self.Fy * Aw * Cv
        # 挠度（活载，未放大）
        delta_live = 5.0 * (w_live_klf / 12.0) * L_in ** 4 / (384.0 * self.E * sec.Ix_in4)
        delta_limit = L_in / 360.0

        v = Verdict()
        v.add(Check("moment", Mu, phi_Mn, Mu / phi_Mn, Mu <= phi_Mn,
                    "kip-in", branch))
        v.add(Check("shear", Vu, phi_Vn, Vu / phi_Vn, Vu <= phi_Vn,
                    "kip", f"h/tw={h_over_tw:.1f}, Cv={Cv}"))
        v.add(Check("deflection_live", delta_live, delta_limit,
                    delta_live / delta_limit, delta_live <= delta_limit,
                    "in", "limit L/360"))
        return v


# --------------------------------------------------------------------------
# 电气 —— NEC 2023
# --------------------------------------------------------------------------

# 75°C 铜导体载流量 (A)，NEC Table 310.16
_CU_AMPACITY_75C = {
    "14": 20, "12": 25, "10": 35, "8": 50, "6": 65, "4": 85, "3": 100,
    "2": 115, "1": 130, "1/0": 150, "2/0": 175, "3/0": 200, "4/0": 230,
    "250": 255, "300": 285, "350": 310, "400": 335, "500": 380,
    "600": 420, "700": 460, "750": 475, "1000": 545,
}

# 导体截面积 (cmil)
_CMIL = {
    "14": 4110, "12": 6530, "10": 10380, "8": 16510, "6": 26240,
    "4": 41740, "3": 52620, "2": 66360, "1": 83690, "1/0": 105600,
    "2/0": 133100, "3/0": 167800, "4/0": 211600, "250": 250000,
    "300": 300000, "350": 350000, "400": 400000, "500": 500000,
    "600": 600000, "700": 700000, "750": 750000, "1000": 1000000,
}

# 75°C 铜导体交流电阻 (ohm/1000ft) 与电抗 (ohm/1000ft)，钢制导管
_CU_R_X_75C = {
    # gauge: (R, X)
    "14": (3.07, 0.058), "12": (1.93, 0.054), "10": (1.21, 0.050),
    "8": (0.764, 0.052), "6": (0.491, 0.051), "4": (0.308, 0.050),
    "3": (0.245, 0.049), "2": (0.194, 0.048), "1": (0.154, 0.046),
    "1/0": (0.122, 0.046), "2/0": (0.0967, 0.045), "3/0": (0.0766, 0.044),
    "4/0": (0.0608, 0.043), "250": (0.0515, 0.043), "300": (0.0429, 0.042),
    "350": (0.0367, 0.041), "400": (0.0321, 0.040), "500": (0.0258, 0.039),
    "600": (0.0214, 0.038),
}

# NEC 310.15(B)(1) 环境温度修正（75°C 导体）
_TEMP_CORRECTION_75C = [
    (10, 1.20), (15, 1.15), (20, 1.11), (25, 1.05), (30, 1.00),
    (35, 0.94), (40, 0.88), (45, 0.82), (50, 0.75), (55, 0.67),
    (60, 0.58), (65, 0.47), (70, 0.33),
]

# NEC 310.15(C)(1) 多导体捆扎修正
_BUNDLE_CORRECTION = {1: 1.00, 2: 1.00, 3: 1.00, 4: 0.80, 5: 0.80,
                      6: 0.80, 7: 0.70, 8: 0.70, 9: 0.70}


def _temp_correction(ambient_c: float) -> float:
    if ambient_c <= _TEMP_CORRECTION_75C[0][0]:
        return _TEMP_CORRECTION_75C[0][1]
    if ambient_c >= _TEMP_CORRECTION_75C[-1][0]:
        return _TEMP_CORRECTION_75C[-1][1]
    for (t1, f1), (t2, f2) in zip(_TEMP_CORRECTION_75C, _TEMP_CORRECTION_75C[1:]):
        if t1 <= ambient_c <= t2:
            r = (ambient_c - t1) / (t2 - t1)
            return f1 + r * (f2 - f1)
    return 1.0


class ElectricalFeederSolver:
    """三相馈线校核：载流量 + 电压降。

    原公开实现用 ΔV = √3·K·I·L/cmil 近似（K=12.9 铜），
    这里改成 R/X 逐段计算，符合 NEC 手册 Part 2 的做法。
    """

    def evaluate(self, load_kva: float, voltage_ll: float, length_ft: float,
                 gauge: str, power_factor: float = 0.90,
                 ambient_c: float = 30.0, conductors_in_conduit: int = 3,
                 vd_limit_pct: float = 3.0) -> Verdict:
        if gauge not in _CU_AMPACITY_75C:
            raise ValueError(f"未知线规 {gauge}，可选：{sorted(_CU_AMPACITY_75C)}")

        i_fl = load_kva * 1000.0 / (math.sqrt(3.0) * voltage_ll)   # A
        i_required = 1.25 * i_fl                                   # NEC 125% 连续负载

        base_amp = _CU_AMPACITY_75C[gauge]
        k_temp = _temp_correction(ambient_c)
        k_bundle = _BUNDLE_CORRECTION.get(min(conductors_in_conduit, 9), 0.70)
        allowable = base_amp * k_temp * k_bundle

        # 电压降：ΔV = √3 · I · (R·cosφ + X·sinφ) · L/1000
        r_ohm_kft, x_ohm_kft = _CU_R_X_75C.get(gauge, (0.0, 0.0))
        sin_phi = math.sqrt(max(0.0, 1.0 - power_factor ** 2))
        z_eff = r_ohm_kft * power_factor + x_ohm_kft * sin_phi     # ohm/1000ft
        dv = math.sqrt(3.0) * i_fl * z_eff * length_ft / 1000.0    # V
        vd_pct = dv / voltage_ll * 100.0

        v = Verdict()
        v.add(Check("ampacity", i_required, allowable,
                    i_required / allowable, i_required <= allowable, "A",
                    f"{gauge}@75C base={base_amp}A ×{k_temp:.2f}×{k_bundle:.2f}"))
        v.add(Check("voltage_drop", vd_pct, vd_limit_pct,
                    vd_pct / vd_limit_pct, vd_pct <= vd_limit_pct, "%",
                    f"pf={power_factor}, L={length_ft}ft"))
        return v


# --------------------------------------------------------------------------
# 机械 —— 管道水力与生命周期成本
# --------------------------------------------------------------------------

class MechanicalHydraulicSolver:
    def __init__(self, discount_rate: float = 0.05, elec_rate_kwh: float = 0.12):
        self.r = discount_rate
        self.rate_kwh = elec_rate_kwh

    def evaluate_loop(self, flow_gpm: float, length_ft: float, pipe_id_in: float,
                      roughness_in: float = 0.00015,
                      water_temp_f: float = 60.0,
                      op_hours_yr: float = 6000.0,
                      pump_eff: float = 0.78, motor_eff: float = 0.92,
                      capital_cost: float = 45000.0,
                      v_min_fps: float = 3.0, v_max_fps: float = 10.0,
                      years: int = 25) -> Verdict:
        q_cfs = flow_gpm * 0.002228
        d_ft = pipe_id_in / 12.0
        area = math.pi * d_ft ** 2 / 4.0
        v_fps = q_cfs / area

        nu = water_nu_ft2_s(water_temp_f)
        re = v_fps * d_ft / nu
        rel_rough = roughness_in / pipe_id_in

        if re < 2000:
            f = 64.0 / max(re, 1e-9)
        else:
            f = 0.25 / (math.log10(rel_rough / 3.7 + 5.74 / re ** 0.9)) ** 2

        hf_ft = f * (length_ft / d_ft) * v_fps ** 2 / (2.0 * G_FPS2)
        hyd_hp = flow_gpm * hf_ft * WATER_LB_PER_GAL / 33000.0
        elec_kw = hyd_hp * KW_PER_HP / (pump_eff * motor_eff)

        annual_energy = elec_kw * op_hours_yr * self.rate_kwh
        annual_maint = capital_cost * 0.03
        pv = sum(1.0 / (1.0 + self.r) ** t for t in range(1, years + 1))
        lcc = capital_cost + (annual_energy + annual_maint) * pv

        v = Verdict()
        v.add(Check("velocity_min", v_min_fps, v_fps, v_min_fps / v_fps,
                    v_fps >= v_min_fps, "fps", "防沉积"))
        v.add(Check("velocity_max", v_fps, v_max_fps, v_fps / v_max_fps,
                    v_fps <= v_max_fps, "fps", "防冲蚀/噪声"))
        return v

    def lifecycle_cost(self, **kw) -> dict[str, float]:
        """返回成本明细，供 agent 比较方案。"""
        flow_gpm = kw["flow_gpm"]
        length_ft = kw["length_ft"]
        pipe_id_in = kw["pipe_id_in"]
        roughness_in = kw.get("roughness_in", 0.00015)
        temp_f = kw.get("water_temp_f", 60.0)
        hours = kw.get("op_hours_yr", 6000.0)
        pump_eff = kw.get("pump_eff", 0.78)
        motor_eff = kw.get("motor_eff", 0.92)
        capital = kw.get("capital_cost", 45000.0)
        years = kw.get("years", 25)

        q_cfs = flow_gpm * 0.002228
        d_ft = pipe_id_in / 12.0
        v_fps = q_cfs / (math.pi * d_ft ** 2 / 4.0)
        re = v_fps * d_ft / water_nu_ft2_s(temp_f)
        f = 0.25 / (math.log10((roughness_in / pipe_id_in) / 3.7
                               + 5.74 / re ** 0.9)) ** 2
        hf = f * (length_ft / d_ft) * v_fps ** 2 / (2 * G_FPS2)
        hp = flow_gpm * hf * WATER_LB_PER_GAL / 33000.0
        kw_e = hp * KW_PER_HP / (pump_eff * motor_eff)
        annual_e = kw_e * hours * self.rate_kwh
        annual_m = capital * 0.03
        pv = sum(1.0 / (1.0 + self.r) ** t for t in range(1, years + 1))
        return {
            "velocity_fps": round(v_fps, 3),
            "reynolds": round(re, 0),
            "friction_factor": round(f, 5),
            "head_loss_ft": round(hf, 2),
            "pump_kw": round(kw_e, 2),
            "annual_energy_usd": round(annual_e, 0),
            "annual_maint_usd": round(annual_m, 0),
            f"total_{years}yr_lcc_usd": round(capital + (annual_e + annual_m) * pv, 0),
        }


# --------------------------------------------------------------------------
# 土木 —— 土方平衡与退距
# --------------------------------------------------------------------------

class CivilEarthworkSolver:
    def evaluate_balance(self, cut_cy: float, fill_cy: float,
                         shrink_factor: float = 0.88,
                         max_mismatch_pct: float = 5.0) -> Verdict:
        net_fill = fill_cy / shrink_factor
        delta = abs(cut_cy - net_fill)
        total = (cut_cy + net_fill) / 2.0
        mismatch = delta / total * 100.0 if total > 0 else 0.0
        v = Verdict()
        v.add(Check("earthwork_balance", mismatch, max_mismatch_pct,
                    mismatch / max_mismatch_pct, mismatch <= max_mismatch_pct,
                    "%", f"cut={cut_cy:.0f}cy fill={fill_cy:.0f}cy → net={net_fill:.0f}cy"))
        return v

    def check_buffer(self, actual_ft: float, required_ft: float = 100.0) -> Verdict:
        v = Verdict()
        v.add(Check("wetland_buffer", required_ft, actual_ft,
                    required_ft / actual_ft if actual_ft > 0 else float("inf"),
                    actual_ft >= required_ft, "ft"))
        return v


# --------------------------------------------------------------------------
# 文档权威性检查 —— 针对失败模式 #1（忽略作废附录）
# --------------------------------------------------------------------------

import re

_SUPERSEDE_PAT = re.compile(
    r"\b(supersed\w*|void|obsolete|not\s+for\s+construction|"
    r"replaced\s+by|see\s+addendum|as\s+revised\s+by)\b", re.IGNORECASE)
_ADDENDUM_PAT = re.compile(r"\b(addend\w*|revision|rev\.?\s*\d+|change\s+order)\b",
                           re.IGNORECASE)


def scan_document_authority(files: dict[str, str]) -> dict[str, Any]:
    """扫一遍文档正文，标出可能作废的文件和附录，供 agent 决定谁说了算。

    files: {路径: 正文文本}。返回按风险排序的提示，不是判决。
    真正的权威序要人（或模型）结合日期/编号判断，这里只做初筛。
    """
    flagged = []
    for path, text in files.items():
        head = text[:4000] if text else ""
        sup = _SUPERSEDE_PAT.search(head)
        add = _ADDENDUM_PAT.search(path + " " + head)
        if sup or add:
            flagged.append({
                "path": path,
                "supersede_hit": sup.group(0) if sup else None,
                "addendum_hit": add.group(0) if add else None,
                "priority": 2 if sup else 1,
            })
    flagged.sort(key=lambda x: -x["priority"])
    return {
        "flagged_count": len(flagged),
        "items": flagged,
        "advice": ("优先读 addendum/revision 文件；标了 superseded/void 的正文不能作为设计依据。"
                   if flagged else "未检出作废标记，但仍需核对文件日期与修订号。"),
    }


# --------------------------------------------------------------------------
# 单位一致性 —— 针对失败模式 #2
# --------------------------------------------------------------------------

_UNIT_HINTS = {
    "ksi": 1000.0, "psi": 1.0, "mpa": 145.038,
    "kip": 1.0, "lb": 0.001, "kn": 0.2248,
    "ft": 1.0, "in": 1.0 / 12.0, "m": 3.28084, "mm": 0.00328084,
    "klf": 1.0, "plf": 0.001, "kn/m": 0.0685,
    "gpm": 1.0, "l/s": 15.85, "cfs": 448.8,
    "psf": 1.0, "ksf": 1000.0, "kpa": 20.885,
}


def unit_scale(value: float, from_unit: str, to_unit: str) -> float:
    """显式换算。不做魔法，单位不认识就报错。"""
    a, b = from_unit.lower().strip(), to_unit.lower().strip()
    if a == b:
        return value
    if a not in _UNIT_HINTS or b not in _UNIT_HINTS:
        raise ValueError(f"不支持的换算 {from_unit}→{to_unit}；"
                         f"已知单位：{sorted(_UNIT_HINTS)}")
    return value * _UNIT_HINTS[a] / _UNIT_HINTS[b]


def check_units_consistent(pairs: list[tuple[str, float, str]]) -> list[dict]:
    """给定 [(标签, 数值, 单位)]，找出量级异常（相差 > 100 倍的同类量）。"""
    groups: dict[str, list[tuple[str, float, str]]] = {}
    for label, val, unit in pairs:
        groups.setdefault(unit.lower(), []).append((label, val, unit))
    issues = []
    for unit, items in groups.items():
        vals = [abs(v) for _, v, _ in items if v]
        if len(vals) >= 2 and max(vals) / min(vals) > 100:
            issues.append({
                "unit": unit,
                "values": [(l, v) for l, v, _ in items],
                "issue": f"同类量相差 {max(vals)/min(vals):.0f} 倍，疑似单位错误",
            })
    return issues


# --------------------------------------------------------------------------
# 自测
# --------------------------------------------------------------------------

if __name__ == "__main__":
    # W18x50 (AISC 手册近似值)
    w18 = WideFlange("W18x50", d_in=18.0, tw_in=0.355, bf_in=7.50, tf_in=0.570,
                     Zx_in3=101.0, Sx_in3=88.9, Ix_in4=800.0, Iy_in4=40.1,
                     J_in4=1.24, ho_in=17.4)
    s = StructuralBeamSolver()
    print("--- W18x50, 30ft 跨, Lb=10ft ---")
    print(s.evaluate(w18, 30.0, 0.5, 1.0, Lb_ft=10.0).as_dict())
    print("--- 同梁 Lb=30ft（无支撑）---")
    print(s.evaluate(w18, 30.0, 0.5, 1.0, Lb_ft=30.0).as_dict())

    e = ElectricalFeederSolver()
    print("\n--- 500kVA @ 480V, 200ft, 4/0 ---")
    print(e.evaluate(500, 480, 200, "4/0", 0.90, 30, 3).as_dict())

    m = MechanicalHydraulicSolver()
    print("\n--- 500gpm, 300ft, 8in ID, 60F ---")
    print(m.evaluate_loop(500, 300, 8.0, water_temp_f=60).as_dict())
    print(m.lifecycle_cost(flow_gpm=500, length_ft=300, pipe_id_in=8.0))

    c = CivilEarthworkSolver()
    print("\n--- 土方 12000/10000 cy ---")
    print(c.evaluate_balance(12000, 10000).as_dict())

    print("\n--- 单位换算 ---")
    print("50 ksi → psi:", unit_scale(50, "ksi", "psi"))
    print("量级异常:", check_units_consistent([("fy", 50, "ksi"), ("fy2", 0.05, "ksi")]))
