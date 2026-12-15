#!/usr/bin/env python3
"""KiCad 工程解析：原理图摘要 / PCB 布局布线量化 / 资料一致性审计。

用法:
    # 原理图：优先调用 kicad-cli 导网表，再转成结构化摘要
    python3 kicad_to_summary.py project.kicad_sch
    python3 kicad_to_summary.py project.kicad_sch --net +3V3
    python3 kicad_to_summary.py project.kicad_sch --format json

    # PCB：布局布线量化（模块可逗号组合）
    python3 kicad_to_summary.py board.kicad_pcb --pcb stats,nets,decap
    python3 kicad_to_summary.py board.kicad_pcb --pcb pads --ref U2
    python3 kicad_to_summary.py board.kicad_pcb --pcb clearance --net +5V
    python3 kicad_to_summary.py board.kicad_pcb --pcb silk,edges

    # 资料一致性审计（BOM / Gerber 是否与 PCB 同步）
    python3 kicad_to_summary.py board.kicad_pcb --audit

设计原则:
    1. 网络关系一律以 kicad-cli 导出的网表为准，绝不手工推导——
       .kicad_sch 里没有网络名，网络靠 wire 坐标 + label 作用域推导，
       自己实现必然出错。
    2. PCB 的几何量测（焊盘坐标、线宽、间距、去耦距离）才由本脚本解析，
       因为 kicad-cli 不提供这些查询。
"""

import argparse
import csv
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from kicad_sexpr import (  # noqa: E402
    attr, children, dist, find, find_all, num, parse, props, pt, pts,
    scalar, seg_seg_dist, text_of, transform,
)

# ---------------------------------------------------------------- 常量

# 电源/地网络识别。先剥掉层次路径前缀再匹配，
# 例如 /Power/+24V -> +24V，/+3V3 -> +3V3
POWER_NET_RE = re.compile(
    r"^[+-]?("
    r"\d+(\.\d+)?V\d*"                     # 3V3 / 5V / +24V / -12V
    r"|P\d+V\d*"                           # P3V3 / P5V
    r"|V\d+V\d*"                           # V3V3 / V5V
    r"|VCC\w*|VDD\w*|VDDA|VSS\w*|VSSA"
    r"|VEE\w*|VAA\w*|VBB\w*|VGG\w*|VPP\w*"
    r"|VBAT\w*|VBUS\w*|VUSB\w*|VIN\w*|VSYS\w*|VREF\w*"
    r"|V[_-]?(USB|CORE|IO|ANALOG|DIG)\w*"
    r"|AVDD\w*|DVDD\w*"
    r"|GND\w*|AGND\w*|DGND\w*|PGND\w*"
    r")",
    re.I,
)

# 地网络家族（GND / AGND / DGND / PGND / VSS / VSSA ...）
GROUND_NET_RE = re.compile(r"^[+-]?((A|D|P|S)?GND\w*|VSSA?\w*)$", re.I)

# 只有位号前缀、没有数值的占位 Value，如 R50 的 Value 写成 "R"
PLACEHOLDER_VALUE_RE = re.compile(r"^[RCUDLQJKTX]\d*$")


def base_net(net):
    """剥掉层次路径，取网络短名：/Power/+24V -> +24V。"""
    return net.rsplit("/", 1)[-1] if net else ""


def is_power_net(net):
    """判断是否电源/地网络。

    除了标准命名，还要识别自动命名里的 VBAT/VDD/VCC 和负电源（-VAA/-12V），
    例如 CH32V307 的 Net-(U2-VBAT)。
    """
    if not net:
        return False
    short = base_net(net)
    if POWER_NET_RE.match(short):
        return True
    return bool(re.search(
        r"(VBAT|VDD|VCC|VDDA|VSSA|AVDD|DVDD|VEE|VAA|VBUS|VUSB)", short, re.I))


def is_ground_net(net):
    """判断是否地网络家族。"""
    if not net:
        return False
    return bool(GROUND_NET_RE.match(base_net(net)))


def all_nets(b):
    """板上出现过的所有网络（走线/过孔/焊盘/铺铜），排除未连接占位网络。"""
    nets = {s["net"] for s in b.segments if s["net"]}
    nets |= {v["net"] for v in b.vias if v["net"]}
    nets |= {p["net"] for f in b.footprints for p in f["pads"] if p["net"]}
    nets |= {z["net"] for z in b.zones if z["net"] and not z.get("keepout")}
    return sorted(n for n in nets if not n.startswith("unconnected-"))


def arc_geometry(a, m, b):
    """三点圆弧 → ((圆心x, 圆心y), 半径, 扫角弧度, 是否正向)，共线返回 None。"""
    ax, ay = a
    mx, my = m
    bx, by = b
    d = 2 * (ax * (by - my) + bx * (my - ay) + mx * (ay - by))
    if abs(d) < 1e-12:
        return None
    a2 = ax * ax + ay * ay
    b2 = bx * bx + by * by
    m2 = mx * mx + my * my
    cx = (a2 * (by - my) + b2 * (my - ay) + m2 * (ay - by)) / d
    cy = (a2 * (mx - bx) + b2 * (ax - mx) + m2 * (bx - ax)) / d
    r = math.hypot(ax - cx, ay - cy)
    if r < 1e-12:
        return None
    ta = math.atan2(ay - cy, ax - cx)
    tm = math.atan2(my - cy, mx - cx)
    tb = math.atan2(by - cy, bx - cx)
    two_pi = 2 * math.pi
    dab = (tb - ta) % two_pi
    dam = (tm - ta) % two_pi
    if dab < 1e-9:
        # 起点终点重合：只有中点也重合时才是退化零弧
        sweep = two_pi if dam > 1e-9 else 0.0
        positive = True
    elif dam <= dab:
        sweep = dab
        positive = True
    else:
        sweep = two_pi - dab
        positive = False
    return (cx, cy), r, sweep, positive


def arc_length(a, m, b):
    """三点圆弧的真实弧长；共线时退回弦长。"""
    g = arc_geometry(a, m, b)
    return g[1] * g[2] if g else dist(a, b)


def arc_points(a, m, b, n=4):
    """把圆弧等角度分成 n 段折线，用于间距计算。"""
    g = arc_geometry(a, m, b)
    if not g or n < 1 or g[2] < 1e-9:
        return [a, b]
    c, r, sweep, positive = g
    ta = math.atan2(a[1] - c[1], a[0] - c[0])
    sign = 1.0 if positive else -1.0
    out = [a]
    for k in range(1, n):
        t = ta + sign * sweep * k / n
        out.append((c[0] + r * math.cos(t), c[1] + r * math.sin(t)))
    out.append(b)
    return out


def fmt_mm(v, nd=2):
    return f"{v:.{nd}f}"


def natkey(s):
    """自然排序键，让 R2 排在 R10 前面。"""
    return [int(t) if t.isdigit() else (t or "").lower()
            for t in re.split(r"(\d+)", str(s))]


# ---------------------------------------------------------------- 原理图

def export_netlist(sch_path):
    """调用 kicad-cli 导出 kicadsexpr 网表。返回 (文本, 错误信息)。"""
    cli = shutil.which("kicad-cli")
    if not cli:
        return None, "未找到 kicad-cli，无法可靠推导网络关系（只提取元件属性）"

    fd, out = tempfile.mkstemp(suffix=".net")
    import os
    os.close(fd)
    try:
        subprocess.run(
            [cli, "sch", "export", "netlist", "-o", out,
             "--format", "kicadsexpr", str(sch_path)],
            check=True, capture_output=True, timeout=300,
        )
        return Path(out).read_text(encoding="utf-8", errors="replace"), None
    except subprocess.CalledProcessError as e:
        msg = (e.stderr or b"").decode("utf-8", "ignore").strip()[:400]
        return None, f"kicad-cli 导出失败：{msg or e}"
    except Exception as e:                                   # noqa: BLE001
        return None, f"kicad-cli 导出异常：{e}"
    finally:
        Path(out).unlink(missing_ok=True)


def parse_netlist(text):
    """解析 kicadsexpr 网表，结构与 enet_to_summary.py 保持一致的字段名。"""
    root = parse(text)
    if not root:
        return {"components": [], "nets": {}, "nc_pins": []}

    comps = []
    for comp in find_all(root, "comp"):
        comps.append({
            "designator": scalar(comp, "ref", "") or "",
            "value": scalar(comp, "value", "") or "",
            "footprint": scalar(comp, "footprint", "") or "",
            "datasheet": scalar(comp, "datasheet", "") or "",
        })

    nets = {}
    nc = []
    nets_node = find(root, "nets") or []
    for net in children(nets_node, "net"):
        name = scalar(net, "name", "") or ""
        members = [{
            "designator": scalar(node, "ref", "") or "",
            "pin_number": scalar(node, "pin", "") or "",
            "pin_name": scalar(node, "pintype", "") or "",
        } for node in children(net, "node")]

        # 空名网络和 unconnected- 前缀都是未连接引脚，不是真实网络
        if not name or name.startswith("unconnected-"):
            nc.extend(members)
        else:
            nets[name] = members

    comps.sort(key=lambda c: natkey(c["designator"]))
    return {"components": comps, "nets": nets, "nc_pins": nc}


def sch_from_sexpr(path, seen=None):
    """回退方案：只从 .kicad_sch 提元件属性（不含网络关系）。

    .kicad_sch 里没有网络名，无法可靠重建连接，因此这里只取位号/值/封装，
    并递归读取层次子页的元件。
    """
    path = Path(path).resolve()
    seen = seen or set()
    if path in seen or not path.exists():
        return []
    seen.add(path)

    root = parse(path.read_text(encoding="utf-8", errors="replace"))
    if not root:
        return []

    out = []
    for sym in children(root, "symbol"):
        p = props(sym)
        ref = p.get("Reference", "")
        # #PWR / #FLG 之类是电源/标志符号，不是实体元件
        if not ref or ref.startswith("#"):
            continue
        out.append({
            "designator": ref,
            "value": p.get("Value", ""),
            "footprint": p.get("Footprint", ""),
            "datasheet": p.get("Datasheet", ""),
        })

    # 递归子页：子页文件名在 (sheet (property "Sheetfile" "xxx.kicad_sch"))
    for sheet in children(root, "sheet"):
        for prop in children(sheet, "property"):
            if len(prop) >= 3 and prop[1] == "Sheetfile":
                sub = path.parent / prop[2]
                out.extend(sch_from_sexpr(sub, seen))
    return out


def sch_summary(path):
    """原理图入口：先 kicad-cli，失败再回退纯属性提取。"""
    text, err = export_netlist(path)
    if text:
        return parse_netlist(text), None
    comps = sch_from_sexpr(path)
    comps.sort(key=lambda c: natkey(c["designator"]))
    return {"components": comps, "nets": {}, "nc_pins": []}, err


# ---------------------------------------------------------------- PCB 模型

class Board:
    """.kicad_pcb 的结构化视图。

    只解析分析需要的部分：封装/焊盘、走线、过孔、铺铜、板框。
    """

    def __init__(self, path):
        self.path = Path(path)
        self.root = parse(self.path.read_text(encoding="utf-8", errors="replace"))
        if not self.root or self.root[0] != "kicad_pcb":
            raise ValueError(f"不是有效的 .kicad_pcb 文件：{path}")
        self.layers = self._layers()
        self.net_names = self._net_table()
        self.footprints = self._footprints()
        self.segments = self._segments()
        self.vias = self._vias()
        self.zones = self._zones()
        self.edges = self._edges()

    def _net_table(self):
        """顶层 (net <编号> "<名称>") 声明表。

        KiCad 9+ 的走线/过孔/铺铜只写 (net 1) 编号，必须查这张表才能得到网络名；
        旧版直接写 (net "GND")。
        """
        out = {}
        for node in children(self.root, "net"):
            if (len(node) >= 3 and isinstance(node[1], str)
                    and isinstance(node[2], str)):
                out[node[1]] = node[2]
        return out

    def _net_of(self, node, prefer_name=False):
        """从节点提取网络名，兼容三种写法：

            (net "GND")               旧格式，直接是名称
            (net 40 "+12V")           封装焊盘：编号 + 名称
            (net 1)                   走线/过孔：只有编号，需查 _net_table
            (net 34) (net_name "...") 铺铜：名称在单独的 net_name 里
        """
        if prefer_name:
            named = text_of(node, "net_name")
            if named:
                return named
        netn = find(node, "net")
        if not netn:
            return None
        # 参数里可能是 [编号, 名称]，遇到非纯数字的字符串即为名称
        for v in netn[1:]:
            if isinstance(v, str) and not v.isdigit():
                return v
        if len(netn) >= 2 and isinstance(netn[1], str):
            return self.net_names.get(netn[1], netn[1])
        return None

    # -- 层与板厚

    def _layers(self):
        node = find(self.root, "layers")
        out = []
        if not node:
            return out
        for item in node[1:]:
            # 层表项形如 (0 "F.Cu" signal)，解析后是 ['0', 'F.Cu', 'signal']
            if isinstance(item, list) and len(item) >= 2:
                out.append({
                    "id": item[0],
                    "name": item[1],
                    "type": item[2] if len(item) > 2 else "",
                })
        return out

    @property
    def cu_layers(self):
        return [l for l in self.layers if l["name"].endswith(".Cu")]

    @property
    def thickness(self):
        gen = find(self.root, "general")
        return num(gen, "thickness") if gen else None

    def copper_thickness(self):
        """从 stackup 读每层铜厚，返回 {层名: mm}。"""
        setup = find(self.root, "setup")
        stack = find(setup, "stackup") if setup else None
        out = {}
        if not stack:
            return out
        for lay in children(stack, "layer"):
            name = lay[1] if len(lay) > 1 else ""
            if scalar(lay, "type") == "copper":
                t = num(lay, "thickness")
                if t:
                    out[name] = t
        return out

    # -- 封装与焊盘

    def _footprints(self):
        out = []
        # KiCad 6+ 用 footprint，v5 用 module
        for node in children(self.root, "footprint") + children(self.root, "module"):
            out.append(self._one_footprint(node))
        return out

    def _one_footprint(self, node):
        p = props(node)
        at = attr(node, "at") or ["0", "0"]
        fx, fy = float(at[0]), float(at[1])
        rot = float(at[2]) if len(at) > 2 else 0.0

        pads = []
        for pad in children(node, "pad"):
            number = pad[1] if len(pad) > 1 else ""
            pat = attr(pad, "at") or ["0", "0"]
            px, py = float(pat[0]), float(pat[1])
            # KiCad 的焊盘 at 角度是板级绝对角，不是相对封装的
            pad_angle = float(pat[2]) if len(pat) > 2 else 0.0
            size = attr(pad, "size")
            # 关键：封装内坐标是相对的，必须做旋转+平移变换
            x, y = transform(fx, fy, rot, px, py)
            # 焊盘实际所在铜层：THT 是 "*.Cu"（贯穿），SMD 是具体层。
            # 必须区分，否则 B.Cu 走线会误撞 F.Cu 的 SMD 焊盘。
            cu = [l for l in attr(pad, "layers") if l.endswith(".Cu")]
            if not cu or any(l.startswith("*") for l in cu) or len(cu) > 1:
                pad_layer = None          # 贯穿所有层
            else:
                pad_layer = cu[0]
            pads.append({
                "number": number,
                "x": x,
                "y": y,
                "w": float(size[0]) if len(size) > 0 else 0.0,
                "h": float(size[1]) if len(size) > 1 else 0.0,
                "angle": pad_angle,
                "net": self._net_of(pad),
                "type": pad[2] if len(pad) > 2 else "",
                "layer": pad_layer,
            })

        return {
            "ref": p.get("Reference", "") or "",
            "value": p.get("Value", "") or "",
            "lib": node[1] if len(node) > 1 and isinstance(node[1], str) else "",
            "x": fx,
            "y": fy,
            "rot": rot,
            "pads": pads,
        }

    def pad_net(self, net):
        """某网络上的所有焊盘（带所属位号）。"""
        out = []
        for f in self.footprints:
            for p in f["pads"]:
                if p["net"] == net:
                    out.append((f, p))
        return out

    # -- 走线 / 过孔 / 铺铜

    def _segments(self):
        out = []
        for node in children(self.root, "segment"):
            a, b = pt(node, "start"), pt(node, "end")
            if not a or not b:
                continue
            out.append({
                "a": a, "b": b, "mid": None,
                "w": num(node, "width", default=0.0),
                "layer": text_of(node, "layer"),
                "net": self._net_of(node),
                "arc": False,
            })
        # KiCad 7+ 支持圆弧走线；保存 mid，长度按真实弧长、间距按折线逼近
        for node in children(self.root, "arc"):
            a, b = pt(node, "start"), pt(node, "end")
            if not a or not b:
                continue
            out.append({
                "a": a, "b": b, "mid": pt(node, "mid"),
                "w": num(node, "width", default=0.0),
                "layer": text_of(node, "layer"),
                "net": self._net_of(node),
                "arc": True,
            })
        return out

    def _vias(self):
        out = []
        for node in children(self.root, "via"):
            at = pt(node, "at")
            if not at:
                continue
            out.append({
                "x": at[0], "y": at[1],
                "size": num(node, "size", default=0.0),
                "drill": num(node, "drill", default=0.0),
                "layers": attr(node, "layers"),
                "net": self._net_of(node),
            })
        return out

    def _zones(self):
        out = []
        for node in children(self.root, "zone"):
            fill = find(node, "fill")
            layer = text_of(node, "layer")
            layers = attr(node, "layers")
            out.append({
                "net": self._net_of(node, prefer_name=True),
                "layer": layer,
                "layers": layers or ([layer] if layer else []),
                "filled": bool(
                    (fill and len(fill) > 1 and fill[1] == "yes")
                    or find(node, "filled_polygon")
                ),
                # KiCad 5 的禁布区也是 zone，但 (net 0) (net_name "") 不是铺铜
                "keepout": bool(find(node, "keepout")),
            })
        return out

    def _edges(self):
        out = []
        for name in ("gr_line", "gr_arc", "gr_rect", "gr_circle",
                     "gr_poly", "gr_curve"):
            for node in children(self.root, name):
                if text_of(node, "layer") != "Edge.Cuts":
                    continue
                out.append({"type": name, "node": node})
        return out

    def bbox(self):
        xs, ys = [], []
        for e in self.edges:
            for x, y in edge_points(e["node"]):
                xs.append(x)
                ys.append(y)
        if not xs:
            return None
        return min(xs), min(ys), max(xs), max(ys)


def edge_points(node):
    """提取一个 Edge.Cuts 图元涉及的所有点（用于包围盒与轮廓连通判断）。

    圆弧必须兼容两种写法，否则连通性判断会把整条外框拆散：
      - 旧版 KiCad 5：`(gr_arc (start cx cy) (end px py) (angle deg))`，start 是圆心
      - 新版 KiCad 6+：`(gr_arc (start x y) (mid x y) (end x y))`
    旧版圆弧的两个端点是 end 和 end 绕圆心旋转 angle 后的点，圆心本身不是端点。
    圆（gr_circle）的 center 也不是圆上的点，需要按半径展开四向极值。
    """
    kind = node[0] if node else ""
    if kind in ("gr_arc", "fp_arc") and not pt(node, "mid"):
        angle = text_of(node, "angle")
        center = pt(node, "start")
        endp = pt(node, "end")
        if angle is not None and center and endp:
            rad = math.radians(float(angle))
            dx, dy = endp[0] - center[0], endp[1] - center[1]
            # y 轴向下，按 KiCad 原值正负方向旋转
            nx = center[0] + dx * math.cos(rad) - dy * math.sin(rad)
            ny = center[1] + dx * math.sin(rad) + dy * math.cos(rad)
            return [endp, (nx, ny)]

    if kind in ("gr_circle", "fp_circle"):
        center = pt(node, "center")
        endp = pt(node, "end")
        if center and endp:
            r = math.hypot(endp[0] - center[0], endp[1] - center[1])
            return [(center[0] + r, center[1]), (center[0] - r, center[1]),
                    (center[0], center[1] + r), (center[0], center[1] - r)]

    out = []
    for key in ("start", "mid", "end", "center"):
        p = pt(node, key)
        if p:
            out.append(p)
    out.extend(pts(node))
    return out


# ---------------------------------------------------------------- PCB 报告

def _edge_groups(b, tol=0.05):
    """把首尾相接的 Edge.Cuts 图元聚合成闭合轮廓。

    返回 [[{"type", "all"}...]]，每个内层列表是一条轮廓上的全部图元。
    """
    items = []
    for e in b.edges:
        allp = edge_points(e["node"])
        if allp:
            items.append({"type": e["type"], "all": allp})

    parent = list(range(len(items)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            # 任一对端点重合（容差内）即视为同一条轮廓
            shared = any(
                abs(p[0] - q[0]) < tol and abs(p[1] - q[1]) < tol
                for p in items[i]["all"] for q in items[j]["all"]
            )
            if shared:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[ri] = rj

    groups = {}
    for i, it in enumerate(items):
        groups.setdefault(find(i), []).append(it)
    return list(groups.values())


def _edge_contours(b):
    """把 Edge.Cuts 聚合成轮廓并判定内外。

    返回 [{"group": [...], "bbox": (x1,y1,x2,y2), "outer": bool}]。
    判断“内部轮廓”不能只看整板包围盒——拼板有多个外框时每个外框都小于整板；
    正确做法是看包围盒是否被另一条轮廓严格包住：被包住的是内部铣槽，否则是外框。
    """
    infos = []
    for g in _edge_groups(b):
        xs = [x for it in g for x, _ in it["all"]]
        ys = [y for it in g for _, y in it["all"]]
        infos.append({"group": g,
                      "bbox": (min(xs), min(ys), max(xs), max(ys))})

    tol = 0.05

    def contains(outer, inner):
        return (
            outer[0] <= inner[0] + tol and outer[1] <= inner[1] + tol
            and outer[2] >= inner[2] - tol and outer[3] >= inner[3] - tol
            and (inner[0] - outer[0] > tol or inner[1] - outer[1] > tol
                 or outer[2] - inner[2] > tol or outer[3] - inner[3] > tol)
        )

    for i, info in enumerate(infos):
        info["outer"] = not any(
            j != i and contains(infos[j]["bbox"], info["bbox"])
            for j in range(len(infos))
        )
    return infos


def detect_slots(b):
    """识别内部封闭轮廓（铣槽 / 隔离槽）。"""
    return [{"bbox": info["bbox"], "parts": len(info["group"])}
            for info in _edge_contours(b) if not info["outer"]]



def report_stats(b):
    out = ["## 板级概况", ""]
    bb = b.bbox()
    out.append(f"- 文件：`{b.path.name}`")
    if bb:
        out.append(f"- 板框：**{bb[2] - bb[0]:.2f} × {bb[3] - bb[1]:.2f} mm**"
                   f"（x {bb[0]:.1f}~{bb[2]:.1f}，y {bb[1]:.1f}~{bb[3]:.1f}）")
    out.append(f"- 铜层：**{len(b.cu_layers)} 层**"
               f"（{', '.join(l['name'] for l in b.cu_layers)}）")
    if b.thickness:
        out.append(f"- 板厚：{b.thickness} mm")
    ct = b.copper_thickness()
    if ct:
        out.append("- 铜厚：" + "，".join(f"{k} {v} mm" for k, v in ct.items()))

    out.append(f"- 封装：**{len(b.footprints)}** 个")
    nets = {s["net"] for s in b.segments if s["net"]}
    nets |= {v["net"] for v in b.vias if v["net"]}
    out.append(f"- 有走线的网络：**{len(nets)}** 个")

    n_arc = sum(1 for s in b.segments if s["arc"])
    out.append(f"- 走线：**{len(b.segments)}** 段"
               + (f"（含 {n_arc} 段圆弧，长度按弧长计算）" if n_arc else ""))

    vg = Counter(f"{v['size']}/{v['drill']}" for v in b.vias)
    out.append(f"- 过孔：**{len(b.vias)}** 个"
               + (f"（{'，'.join(f'{k} mm: {c}' for k, c in vg.most_common())}）"
                  if vg else ""))
    # GND 缝合过孔占比是双面回流质量的粗略指标
    gnd_vias = sum(1 for v in b.vias if is_ground_net(v["net"]))
    if b.vias:
        out.append(f"- GND 缝合过孔：{gnd_vias} 个"
                   f"（占 {gnd_vias / len(b.vias) * 100:.0f}%）")

    pours = [z for z in b.zones if not z.get("keepout")]
    keepouts = [z for z in b.zones if z.get("keepout")]
    if pours:
        out.append(f"- 铺铜：**{len(pours)}** 个 zone")
        for z in pours:
            out.append(f"  - `{z['net'] or '(无网络)'}` @ {', '.join(z['layers'])}")
    else:
        out.append("- 铺铜：无")
    if keepouts:
        out.append(f"- 禁布区（keepout）：**{len(keepouts)}** 个")

    slots = detect_slots(b)
    if slots:
        out.append(f"- 内部铣槽 / 内轮廓：**{len(slots)}** 处")
        for s in slots:
            x1, y1, x2, y2 = s["bbox"]
            out.append(f"  - x {x1:.1f}~{x2:.1f}, y {y1:.1f}~{y2:.1f}"
                       f"（{x2 - x1:.1f} × {y2 - y1:.1f} mm，{s['parts']} 段）")
    out.append("")
    return out


def report_nets(b, only=None):
    """按网络汇总线宽、总长、所在层、过孔数。"""
    agg = {}
    for s in b.segments:
        n = s["net"]
        if not n or (only and n != only):
            continue
        a = agg.setdefault(n, {"w": set(), "len": 0.0, "layers": set(),
                               "n": 0, "vias": 0})
        a["w"].add(round(s["w"], 3))
        if s["arc"] and s.get("mid"):
            a["len"] += arc_length(s["a"], s["mid"], s["b"])
        else:
            a["len"] += dist(s["a"], s["b"])
        a["layers"].add(s["layer"])
        a["n"] += 1
    for v in b.vias:
        n = v["net"]
        if n in agg:
            agg[n]["vias"] += 1

    if not agg:
        return [f"## 网络统计：{only or '全部'}", "", "- 无走线数据", ""]

    out = [f"## 网络统计：{only or '全部'}", ""]
    out.append("| 网络 | 段数 | 总长(mm) | 线宽(mm) | 层 | 过孔 |")
    out.append("|---|---|---|---|---|---|")
    for n, a in sorted(agg.items(), key=lambda kv: -kv[1]["len"]):
        ws = "/".join(f"{w:g}" for w in sorted(a["w"]))
        ls = "/".join(sorted(x.replace(".Cu", "") for x in a["layers"] if x))
        out.append(f"| `{n}` | {a['n']} | {a['len']:.1f} | {ws} | {ls} | {a['vias']} |")
    out.append("")
    return out


def report_pads(b, ref=None):
    """输出封装的焊盘板级绝对坐标（已做旋转 + 平移变换）。"""
    fps = [f for f in b.footprints if not ref or f["ref"] == ref]
    if not fps:
        return ["## 焊盘坐标", "", f"- 未找到封装 `{ref}`", ""]

    out = ["## 焊盘坐标（板级绝对坐标）", ""]
    for f in fps:
        out.append(f"### {f['ref']} — {f['value']}")
        out.append(f"- 封装：`{f['lib']}`")
        out.append(f"- 位置：({f['x']:.2f}, {f['y']:.2f})，旋转 {f['rot']:g}°")
        out.append("")
        out.append("| 焊盘 | x | y | 宽 | 高 | 网络 |")
        out.append("|---|---|---|---|---|---|")
        for p in f["pads"]:
            out.append(f"| {p['number']} | {p['x']:.2f} | {p['y']:.2f} | "
                       f"{p['w']:g} | {p['h']:g} | `{p['net'] or ''}` |")
        out.append("")
    return out


def report_decap(b, warn_mm=5.0):
    """IC 电源引脚到最近去耦电容的距离——判断去耦是否就近。

    只检查 U*/IC* 器件：继电器线圈、LED、二极管不需要就近去耦，
    否则会产生大量无意义的"距离过远"告警。
    候选电容必须自身有焊盘接在该电源网络上，不能随便拿一个接地电容充数。
    """
    caps = [f for f in b.footprints if re.match(r"^(C|CAP)\d", f["ref"])]
    rows = []
    for f in b.footprints:
        # 只检查 IC：位号可能是 U* 或 IC*（老设计常用 IC1、IC2）
        if not re.match(r"^(U|IC|UN)\d", f["ref"]):
            continue
        for p in f["pads"]:
            if not is_power_net(p["net"]):
                continue
            # 地脚不单独检查：地回流靠平面，不由单个电容位置决定
            if is_ground_net(p["net"]):
                continue
            best = None
            for c in caps:
                # 该电容必须在同一电源轨上（至少一个焊盘同网络）
                on_rail = any(cp["net"] == p["net"] for cp in c["pads"])
                if not on_rail:
                    continue
                for cp in c["pads"]:
                    # 只看该电容连接到此电源轨或地的焊盘
                    if cp["net"] != p["net"] and not is_ground_net(cp["net"]):
                        continue
                    d = dist((p["x"], p["y"]), (cp["x"], cp["y"]))
                    if best is None or d < best[0]:
                        best = (d, c["ref"], cp["number"], cp["net"])
            if best:
                rows.append((f["ref"], p["number"], p["net"], *best))

    if not rows:
        return ["## 去耦电容距离", "", "- 未识别到 IC 电源引脚或电容", ""]

    # 同一器件的多个同号焊盘（如 SOT-223 的 tab）只保留最近的那条
    dedup = {}
    for row in rows:
        key = (row[0], row[1])
        if key not in dedup or row[3] < dedup[key][3]:
            dedup[key] = row
    rows = list(dedup.values())

    rows.sort(key=lambda r: -r[3])
    out = ["## 去耦电容距离", "",
           f"IC 电源引脚到最近去耦电容焊盘的直线距离（> {warn_mm:g} mm 标 ⚠️）：", "",
           "| 器件 | 脚 | 电源网络 | 距离(mm) | 最近电容 | 电容网络 |",
           "|---|---|---|---|---|---|"]
    for ref, pin, net, d, cref, cpin, cnet in rows:
        flag = " ⚠️" if d > warn_mm else ""
        out.append(f"| {ref} | {pin} | `{net}` | {d:.1f}{flag} | "
                   f"{cref}.{cpin} | `{cnet or ''}` |")
    out.append("")
    return out


def net_shapes(b, net):
    """把某网络的所有几何要素统一成 (端点A, 端点B, 半径, 层)。

    走线用两端点 + 半线宽；圆弧拆成折线；
    焊盘用长轴线段 + 短边半径近似圆角长条（stadium），比内切圆准确得多；
    过孔退化为点 + 半径。
    """
    shapes = []
    for s in b.segments:
        if s["net"] != net:
            continue
        layer, r = s["layer"], s["w"] / 2
        if s["arc"] and s.get("mid"):
            g = arc_geometry(s["a"], s["mid"], s["b"])
            # 按每段不超过 22.5° 自适应细分，避免大半径圆弧折线误差过大
            n = min(16, max(2, int(math.ceil(g[2] / (math.pi / 8))))) if g else 1
            pts_list = arc_points(s["a"], s["mid"], s["b"], n=n)
            for p, q in zip(pts_list, pts_list[1:]):
                shapes.append((p, q, r, layer))
        else:
            shapes.append((s["a"], s["b"], r, layer))
    for v in b.vias:
        if v["net"] == net:
            shapes.append(((v["x"], v["y"]), (v["x"], v["y"]),
                           v["size"] / 2, None))
    for f in b.footprints:
        for p in f["pads"]:
            if p["net"] != net:
                continue
            w, h = p["w"], p["h"]
            r = min(w, h) / 2
            long_side = max(w, h)
            if long_side > min(w, h) + 1e-6:
                half = (long_side - min(w, h)) / 2
                ang = math.radians(p.get("angle", 0.0))
                if w >= h:
                    # 长边沿焊盘局部 x 轴，按绝对角度旋转
                    dx, dy = math.cos(ang), -math.sin(ang)
                else:
                    # 长边沿焊盘局部 y 轴
                    dx, dy = math.sin(ang), math.cos(ang)
                a = (p["x"] - dx * half, p["y"] - dy * half)
                c = (p["x"] + dx * half, p["y"] + dy * half)
                shapes.append((a, c, r, p["layer"]))
            else:
                shapes.append(((p["x"], p["y"]), (p["x"], p["y"]),
                               r, p["layer"]))
    return shapes


def _shape_bbox(sh):
    """形状的外包围盒（已含半径）。"""
    (ax, ay), (bx, by), r = sh[0], sh[1], sh[2]
    return (min(ax, bx) - r, min(ay, by) - r, max(ax, bx) + r, max(ay, by) + r)


def net_gap(b, n1, n2):
    """两个网络之间的最小净间距（已扣除线宽/焊盘半径）。

    用 5mm 空间网格预筛候选：4 层板上 GND 一个网络就有上千个形状，
    直接两两比较是 O(n²)，会跑到超时。
    """
    A = net_shapes(b, n1)
    C = net_shapes(b, n2)
    if not A or not C:
        return (float("inf"), None)

    cell = 5.0
    grid = {}
    cb = [_shape_bbox(c) for c in C]
    for idx, bb in enumerate(cb):
        for i in range(int(math.floor(bb[0] / cell)),
                       int(math.floor(bb[2] / cell)) + 1):
            for j in range(int(math.floor(bb[1] / cell)),
                           int(math.floor(bb[3] / cell)) + 1):
                grid.setdefault((i, j), []).append(idx)

    best = (float("inf"), None)
    # 先用第一个形状对全量 C 求初始距离，避免初始 best=inf 时搜索范围退化成自身格子
    a0 = A[0]
    for c in C:
        if a0[3] and c[3] and a0[3] != c[3]:
            continue
        d = seg_seg_dist(a0[0], a0[1], c[0], c[1]) - a0[2] - c[2]
        if d < best[0]:
            best = (d, (a0[3] or "通孔", c[3] or "通孔"))

    for a in A[1:]:
        ab = _shape_bbox(a)
        if best[0] == float("inf"):
            # 第一个形状与 C 全都不同层时 best 仍为 inf，退回全量比较
            cand = range(len(C))
        else:
            pad = max(0.0, best[0]) + 1e-6
            cand = set()
            for i in range(int(math.floor((ab[0] - pad) / cell)),
                           int(math.floor((ab[2] + pad) / cell)) + 1):
                for j in range(int(math.floor((ab[1] - pad) / cell)),
                               int(math.floor((ab[3] + pad) / cell)) + 1):
                    hit = grid.get((i, j))
                    if hit:
                        cand.update(hit)
        for idx in cand:
            c = C[idx]
            # 快速包围盒下界剪枝
            if best[0] != float("inf"):
                g = max(ab[0] - cb[idx][2], cb[idx][0] - ab[2],
                        ab[1] - cb[idx][3], cb[idx][1] - ab[3])
                if g >= best[0]:
                    continue
            # 两者都有明确层且不同层 → 不构成同层间距问题
            if a[3] and c[3] and a[3] != c[3]:
                continue
            d = seg_seg_dist(a[0], a[1], c[0], c[1]) - a[2] - c[2]
            if d < best[0]:
                best = (d, (a[3] or "通孔", c[3] or "通孔"))
    return best


def report_clearance(b, net=None):
    note = "- 注：仅统计走线 / 过孔 / 焊盘，不含铺铜区域（zone）与板边距离。"
    if net:
        out = [f"## 间距检查：`{net}` 与其它网络", ""]
        actual = all_nets(b)
        if net not in actual:
            return out + [f"- 未找到网络 `{net}`", ""]
        others = [n for n in actual if n != net]
        rows = []
        for o in others:
            d, where = net_gap(b, net, o)
            if d < float("inf"):
                rows.append((d, o, where))
        rows.sort()
        out.append("| 对端网络 | 最小间距(mm) | 所在层 |")
        out.append("|---|---|---|")
        for d, o, where in rows[:30]:
            out.append(f"| `{o}` | {d:.2f} | {where[0]} / {where[1]} |")
        out.append("")
        out.append(note)
        out.append("")
        return out

    # 未指定网络：扫描电源/地网络两两之间的最小间距
    hot = [n for n in all_nets(b) if is_power_net(n)]
    out = ["## 间距检查：电源 / 地网络两两最小间距", ""]
    if not hot:
        return out + ["- 未识别到电源/地网络", ""]
    out.append("| 网络 A | 网络 B | 最小间距(mm) |")
    out.append("|---|---|---|")
    for i, a in enumerate(hot):
        for c in hot[i + 1:]:
            d, _ = net_gap(b, a, c)
            if d < float("inf"):
                out.append(f"| `{a}` | `{c}` | {d:.2f} |")
    out.append("")
    out.append(note)
    out.append("")
    return out


def _is_hidden(node):
    """判断节点是否隐藏：旧格式写裸原子 `hide`，KiCad 8+ 写 `(hide yes)`。"""
    for c in node:
        if c == "hide":
            return True
        if isinstance(c, list) and c and c[0] == "hide":
            if len(c) == 1:
                return True
            return str(c[1]).lower() not in ("no", "false", "0")
    return False


def report_silk(b):
    """列出丝印文字及旋转角，揪出装壳后倒读的文字。

    兼容两代写法：
      - 较新版本（KiCad 8+）：位号/值在 `(property "Reference"/"Value" "文本" (at ...))`
      - KiCad 5/6：在 `(fp_text reference/value/user "文本" (at ...))`
    注意：
      - 封装内文字的坐标是相对封装原点的，必须做旋转+平移到板坐标
      - 文字旋转角是绝对角，不要再叠加封装旋转角
      - `${REFERENCE}`/`%R`、`${VALUE}`/`%V` 是占位符，要按所属封装展开
      - 带 hide 的文字不参与丝印检查
    """
    rows = []
    seen = set()

    def add_row(text, x, y, rot, layer):
        text = str(text).replace("\r", " ").replace("\n", " ")
        if not text:
            return
        key = (text, round(x, 3), round(y, 3), round(rot % 360, 2), layer)
        if key in seen:
            return
        seen.add(key)
        rows.append((text, x, y, rot, layer))

    for node in children(b.root, "gr_text"):
        layer = text_of(node, "layer")
        if not layer or "SilkS" not in layer or _is_hidden(node):
            continue
        at = attr(node, "at")
        if not at or len(at) < 2:
            continue
        add_row(node[1], float(at[0]), float(at[1]),
                float(at[2]) if len(at) > 2 else 0.0, layer)

    for kind in ("footprint", "module"):
        for node in children(b.root, kind):
            at = attr(node, "at") or ["0", "0"]
            fx, fy = float(at[0]), float(at[1])
            frot = float(at[2]) if len(at) > 2 else 0.0
            p = props(node)
            ref = p.get("Reference", "") or ""
            val = p.get("Value", "") or ""

            def expand(raw):
                return (str(raw)
                        .replace("${REFERENCE}", ref).replace("${VALUE}", val)
                        .replace("%R", ref).replace("%V", val))

            # 较新版本（KiCad 8+）：property "Reference" / "Value"
            for prop in children(node, "property"):
                if len(prop) < 3 or prop[1] not in ("Reference", "Value"):
                    continue
                layer = text_of(prop, "layer")
                if not layer or "SilkS" not in layer or _is_hidden(prop):
                    continue
                tat = attr(prop, "at") or ["0", "0"]
                if len(tat) < 2:
                    continue
                x, y = transform(fx, fy, frot, float(tat[0]), float(tat[1]))
                add_row(expand(prop[2]), x, y,
                        float(tat[2]) if len(tat) > 2 else 0.0, layer)

            # KiCad 5/6：fp_text reference / value / user
            for t in children(node, "fp_text"):
                if len(t) < 3 or t[1] not in ("reference", "value", "user"):
                    continue
                layer = text_of(t, "layer")
                if not layer or "SilkS" not in layer or _is_hidden(t):
                    continue
                tat = attr(t, "at") or ["0", "0"]
                if len(tat) < 2:
                    continue
                x, y = transform(fx, fy, frot, float(tat[0]), float(tat[1]))
                add_row(expand(t[2]), x, y,
                        float(tat[2]) if len(tat) > 2 else 0.0, layer)

    if not rows:
        return ["## 丝印文字", "", "- 未找到丝印文字", ""]

    out = ["## 丝印文字", ""]
    out.append("| 文字 | x | y | 旋转 | 层 |")
    out.append("|---|---|---|---|---|")
    odd = 0
    for text, x, y, rot, layer in rows:
        r = rot % 360
        flag = abs(r - 180.0) <= 0.5 or abs(r - 270.0) <= 0.5
        if flag:
            odd += 1
        safe = text.replace("|", "\\|")
        out.append(f"| {safe} | {x:.1f} | {y:.1f} | {r:g}°"
                   f"{' ⚠️' if flag else ''} | {layer} |")
    out.append("")
    if odd:
        out.append(f"- ⚠️ 有 **{odd}** 处丝印旋转 180°/270°，"
                   f"装壳后可能倒读，建议核对")
        out.append("")
    return out


def report_edges(b):
    """按闭合轮廓聚合列出板框与内部铣槽（Edge.Cuts）。"""
    bb = b.bbox()
    out = ["## 板框与铣槽（Edge.Cuts）", ""]
    if bb:
        out.append(f"- 外框尺寸：{bb[2] - bb[0]:.2f} × {bb[3] - bb[1]:.2f} mm")
    out.append(f"- 图元总数：{len(b.edges)}")
    out.append("")
    out.append("| 轮廓 | 图元数 | 坐标范围 | 说明 |")
    out.append("|---|---|---|---|")
    for info in _edge_contours(b):
        g = info["group"]
        x1, y1, x2, y2 = info["bbox"]
        desc = "外框" if info["outer"] else "内部铣槽 / 隔离槽"
        kinds = "/".join(sorted({it["type"] for it in g}))
        out.append(f"| {kinds} | {len(g)} | x {x1:.1f}~{x2:.1f}, "
                   f"y {y1:.1f}~{y2:.1f} | {desc} |")
    out.append("")
    return out


# ---------------------------------------------------------------- 资料审计

def fp_key(s):
    """封装比较时忽略库前缀：Lib:Footprint -> Footprint。"""
    return s.split(":")[-1] if s else ""


def load_bom(path):
    """读取 BOM CSV，返回 {位号: (值, 封装)}，自动识别列名。"""
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    except Exception:                                       # noqa: BLE001
        return {}
    if not rows:
        return {}

    cols = {c.lower(): c for c in rows[0].keys() if c}
    ref_col = next((cols[k] for k in cols
                    if "designator" in k or "reference" in k), None)
    val_col = next((cols[k] for k in cols if k in ("comment", "value")), None)
    fp_col = next((cols[k] for k in cols if "footprint" in k), None)
    if not ref_col:
        return {}

    out = {}
    for r in rows:
        for ref in re.split(r"[,;\s]+", r.get(ref_col) or ""):
            if ref:
                out[ref] = (r.get(val_col, "") if val_col else "",
                            r.get(fp_col, "") if fp_col else "")
    return out


def fmt_time(ts):
    import datetime
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def report_audit(b):
    """比对 BOM / Gerber 与 PCB：时间戳 + 值 + 封装 + 占位符。"""
    proj = b.path.parent
    pcb_mtime = b.path.stat().st_mtime
    out = ["## 资料一致性审计", ""]
    out.append(f"- PCB：`{b.path.name}`，修改时间 {fmt_time(pcb_mtime)}")

    # 1. BOM 比对
    bom_files = sorted(proj.rglob("*.csv"))
    if not bom_files:
        out.append("- BOM：未找到 CSV")
    found_bom = False
    pcb_map = {f["ref"]: (f["value"], f["lib"]) for f in b.footprints if f["ref"]}
    for bom in bom_files:
        bm = load_bom(bom)
        if not bm:
            continue
        found_bom = True
        out.append(f"- BOM：`{bom.relative_to(proj)}`，"
                   f"修改时间 {fmt_time(bom.stat().st_mtime)}")
        if bom.stat().st_mtime < pcb_mtime:
            days = (pcb_mtime - bom.stat().st_mtime) / 86400
            out.append(f"  - ⚠️ BOM 比 PCB 旧 {days:.1f} 天，可能未重新生成")
        diff = 0
        for ref, (v, fp) in bm.items():
            if ref not in pcb_map:
                continue
            pv, pfp = pcb_map[ref]
            if v and pv and v.strip() != pv.strip():
                out.append(f"  - **值不一致** {ref}：BOM=`{v}` / PCB=`{pv}`")
                diff += 1
            if fp and pfp and fp_key(fp) != fp_key(pfp):
                out.append(f"  - **封装不一致** {ref}：BOM=`{fp}` / PCB=`{pfp}`")
                diff += 1
        if not diff:
            out.append("  - ✅ 值与封装一致")
    if bom_files and not found_bom:
        out.append(f"- BOM：发现 {len(bom_files)} 个 CSV，但无法识别位号列")

    # 2. 占位值检查（Value 只写了前缀，如 "R"）
    ph = [f for f in b.footprints
          if f["value"] and PLACEHOLDER_VALUE_RE.match(f["value"].strip())]
    if ph:
        out.append(f"- ⚠️ **{len(ph)}** 个元件 Value 是占位符（未填实际值）：")
        out.append("  - " + ", ".join(f"{f['ref']}={f['value']}" for f in ph))

    # 3. Gerber 时间戳
    gfiles = []
    gdir = proj / "gerber"
    if gdir.exists():
        gfiles = [p for p in gdir.rglob("*") if p.is_file()]
    gfiles += [p for p in proj.glob("*.zip") if "gerber" in p.name.lower()]
    if gfiles:
        newest = max(gfiles, key=lambda p: p.stat().st_mtime)
        out.append(f"- Gerber：最新文件 `{newest.relative_to(proj)}`，"
                   f"修改时间 {fmt_time(newest.stat().st_mtime)}")
        if newest.stat().st_mtime < pcb_mtime:
            days = (pcb_mtime - newest.stat().st_mtime) / 86400
            out.append(f"  - ⚠️ Gerber 比 PCB 旧 {days:.1f} 天，需要重新导出")
        else:
            out.append("  - ✅ Gerber 不早于 PCB")
    else:
        out.append("- Gerber：未找到输出文件")

    out.append("")
    return out


# ---------------------------------------------------------------- 原理图输出

def render_sch(data, net_query=None, warning=None):
    comps = data["components"]
    nets = data["nets"]
    nc = data["nc_pins"]

    out = ["# KiCad 原理图摘要", ""]
    out.append(f"- 元件数：**{len(comps)}**")
    out.append(f"- 网络数：**{len(nets)}**")
    out.append(f"- 未连接引脚：**{len(nc)}**")
    out.append("")
    if warning:
        out.append(f"> ⚠️ {warning}")
        out.append("")

    out.append("## 元件清单")
    out.append("")
    out.append("| 位号 | 值 | 封装 |")
    out.append("|---|---|---|")
    for c in comps:
        out.append(f"| {c['designator']} | {c['value']} | {c['footprint']} |")
    out.append("")

    power = [(n, p) for n, p in nets.items() if is_power_net(n)]
    signal = [(n, p) for n, p in nets.items() if not is_power_net(n)]
    power.sort(key=lambda kv: natkey(kv[0]))
    signal.sort(key=lambda kv: natkey(kv[0]))

    out.append("## 电源 / 地网络")
    out.append("")
    if power:
        for n, pins in power:
            members = ", ".join(f"{p['designator']}.{p['pin_number']}"
                                for p in pins)
            out.append(f"- **{n}**（{len(pins)} 脚）：{members}")
    else:
        out.append("- 未识别到电源/地网络")
    out.append("")

    out.append("## 信号网络")
    out.append("")
    if signal:
        for n, pins in signal:
            members = ", ".join(f"{p['designator']}.{p['pin_number']}"
                                for p in pins)
            out.append(f"- **{n}**（{len(pins)} 脚）：{members}")
    else:
        out.append("- 无")
    out.append("")

    if nc:
        out.append("## 未连接引脚 (NC)")
        out.append("")
        for p in nc:
            out.append(f"- {p['designator']}.{p['pin_number']}")
        out.append("")

    if net_query:
        out.append(f"## 网络查询：{net_query}")
        out.append("")
        pins = nets.get(net_query)
        if pins:
            out.append("| 位号 | 引脚号 | 引脚类型 |")
            out.append("|---|---|---|")
            for p in pins:
                out.append(f"| {p['designator']} | {p['pin_number']} | "
                           f"{p['pin_name']} |")
        else:
            out.append("未找到该网络")
        out.append("")

    return out


# ---------------------------------------------------------------- 入口

PCB_MODULES = {
    "stats": lambda b, a: report_stats(b),
    "nets": lambda b, a: report_nets(b, a.net),
    "pads": lambda b, a: report_pads(b, a.ref),
    "decap": lambda b, a: report_decap(b),
    "clearance": lambda b, a: report_clearance(b, a.net),
    "silk": lambda b, a: report_silk(b),
    "edges": lambda b, a: report_edges(b),
    "audit": lambda b, a: report_audit(b),
}


def board_to_dict(b):
    return {
        "file": str(b.path),
        "bbox": b.bbox(),
        "thickness": b.thickness,
        "copper_thickness": b.copper_thickness(),
        "layers": b.layers,
        "footprints": b.footprints,
        "segments": b.segments,
        "vias": b.vias,
        "zones": b.zones,
        "edges": [{"type": e["type"], "points": edge_points(e["node"])}
                  for e in b.edges],
    }


def main():
    ap = argparse.ArgumentParser(
        description="KiCad 原理图 / PCB 解析：摘要、布局布线量化、资料审计",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("path", help=".kicad_sch 或 .kicad_pcb 文件")
    ap.add_argument("--format", choices=["md", "json"], default="md")
    ap.add_argument("--net", help="查询单个网络（原理图查询 / PCB 间距）")
    ap.add_argument("--ref", help="指定元件位号（配合 --pcb pads）")
    ap.add_argument("--pcb", default="",
                    help=f"PCB 分析模块，逗号分隔：{','.join(PCB_MODULES)}")
    ap.add_argument("--audit", action="store_true", help="执行资料一致性审计")
    ap.add_argument("--out", help="输出文件（默认 stdout）")
    args = ap.parse_args()

    p = Path(args.path)
    if not p.exists():
        sys.exit(f"文件不存在：{p}")
    if p.is_dir():
        sys.exit(f"输入是目录而不是文件：{p}")
    suffix = p.suffix.lower()
    if suffix not in (".kicad_pcb", ".kicad_sch"):
        sys.exit(f"不支持的文件类型：{p.suffix}（仅支持 .kicad_sch / .kicad_pcb）")

    if suffix == ".kicad_pcb":
        board = Board(p)
        if args.format == "json":
            data = board_to_dict(board)
            if args.audit:
                data["audit"] = report_audit(board)
            lines = json.dumps(data, ensure_ascii=False, indent=2)
        else:
            mods = [m.strip() for m in args.pcb.split(",") if m.strip()] or ["stats"]
            out = []
            for m in mods:
                fn = PCB_MODULES.get(m)
                if not fn:
                    out.append(f"> 未知模块 `{m}`，可选：{', '.join(PCB_MODULES)}")
                    out.append("")
                    continue
                out.extend(fn(board, args))
            if args.audit and "audit" not in mods:
                out.extend(report_audit(board))
            lines = "\n".join(out)
    else:
        data, err = sch_summary(p)
        if args.format == "json":
            if err:
                data = dict(data, warning=err)
            lines = json.dumps(data, ensure_ascii=False, indent=2)
        else:
            lines = "\n".join(render_sch(data, args.net, err))

    if args.out:
        Path(args.out).write_text(lines, encoding="utf-8")
        print(f"已写入 {args.out}")
    else:
        sys.stdout.write(lines if lines.endswith("\n") else lines + "\n")


if __name__ == "__main__":
    main()
