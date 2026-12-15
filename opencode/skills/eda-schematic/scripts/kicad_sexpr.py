#!/usr/bin/env python3
"""KiCad S 表达式解析器（.kicad_sch / .kicad_pcb / 网表共用）。

KiCad 6+ 的工程文件是标准 S 表达式，例如：

    (kicad_pcb (version 20240108) (generator pcbnew)
      (footprint "Package_QFP:LQFP-48_7x7mm_P0.5mm"
        (at 190 80)
        (property "Reference" "U2")
        ...
      )
    )

本模块用一次正则扫描完成分词，把文本转成嵌套 list，再提供一组
查找工具。目的是让每次分析电路板时不必重复手写脆弱的正则。

典型用法：

    from kicad_sexpr import parse, children, find, attr, props

    root = parse(open("board.kicad_pcb", encoding="utf-8").read())
    for fp in children(root, "footprint"):
        p = props(fp)                       # {"Reference": "U2", "Value": "..."}
        print(p.get("Reference"), p.get("Value"))
"""

import math
import re

# 一次扫描完成分词：引号字符串 / 括号 / 裸符号。
# 引号内允许转义，因此用 (?:[^"\\]|\\.)* 而不是 [^"]*。
_TOKEN_RE = re.compile(r'"(?:[^"\\]|\\.)*"|[()]|[^\s()"]+')


def tokenize(text):
    """把 S 表达式文本切成 token 流（生成器，避免大文件重复分配内存）。"""
    for m in _TOKEN_RE.finditer(text):
        tok = m.group(0)
        if tok in ("(", ")"):
            yield tok
        elif tok[0] == '"':
            # KiCad 只转义 \" 和 \\，先还原引号再还原反斜杠，顺序不能反
            yield tok[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        else:
            yield tok


def parse(text):
    """解析整段文本，返回顶层节点（嵌套 list）。

    正常文件只有一个顶层节点，例如 ["kicad_pcb", ["version", "20240108"], ...]。
    遇到多余的右括号会容错跳过，不抛异常——分析场景下宁可少解析也不要中断。
    """
    stack = [[]]
    for tok in tokenize(text):
        if tok == "(":
            stack.append([])
        elif tok == ")":
            if len(stack) < 2:      # 多余的右括号，跳过
                continue
            node = stack.pop()
            stack[-1].append(node)
        else:
            stack[-1].append(tok)
    return stack[0][0] if stack[0] and isinstance(stack[0][0], list) else None


# ---------------------------------------------------------------- 查找工具

def children(node, name):
    """直接子节点中 key == name 的节点列表（不递归）。"""
    if not node:
        return []
    return [c for c in node[1:] if isinstance(c, list) and c and c[0] == name]


def find(node, name):
    """第一个直接子节点，找不到返回 None。"""
    if not node:
        return None
    for c in node[1:]:
        if isinstance(c, list) and c and c[0] == name:
            return c
    return None


def find_all(node, name):
    """递归查找所有同名节点（跨层级，返回列表）。"""
    out = []
    if not node:
        return out
    stack = [node]
    while stack:
        cur = stack.pop()
        for c in cur[1:]:
            if isinstance(c, list) and c:
                if c[0] == name:
                    out.append(c)
                stack.append(c)
    return out


def attr(node, name):
    """取 (name a b c) 的标量参数，返回字符串列表。"""
    n = find(node, name)
    if not n:
        return []
    return [x for x in n[1:] if isinstance(x, str)]


def scalar(node, name, default=None):
    """取 (name value) 的单个字符串值。"""
    a = attr(node, name)
    return a[0] if a else default


def num(node, name, idx=0, default=None):
    """取 (name a b c) 中第 idx 个数值，失败返回 default。"""
    a = attr(node, name)
    if len(a) <= idx:
        return default
    try:
        return float(a[idx])
    except ValueError:
        return default


def props(node):
    """收集 (property "Name" "Value" ...) 为 dict。

    兼容两种情况：
      - KiCad 7+：封装内用 (property "Reference" "U2" ...)
      - KiCad 6 及更早：用 (fp_text reference "U2" ...)
    """
    out = {}
    if not node:
        return out
    for c in node[1:]:
        if isinstance(c, list) and len(c) >= 3 and c[0] == "property" and isinstance(c[1], str):
            out[c[1]] = c[2]
    for c in node[1:]:
        if isinstance(c, list) and len(c) >= 3 and c[0] == "fp_text" and isinstance(c[1], str):
            # fp_text 用小写关键字，统一成首字母大写以便与 property 对齐
            key = {"reference": "Reference", "value": "Value"}.get(c[1])
            if key and key not in out:
                out[key] = c[2]
    return out


def text_of(node, name):
    """取 (name "字符串") 的字符串值，例如 (layer "F.Cu") / (net "GND")。"""
    n = find(node, name)
    if n and len(n) > 1 and isinstance(n[1], str):
        return n[1]
    return None


def pt(node, name):
    """取 (name x y) 的浮点坐标，返回 (x, y) 或 None。"""
    a = attr(node, name)
    if len(a) >= 2:
        try:
            return float(a[0]), float(a[1])
        except ValueError:
            return None
    return None


def pts(node, name="pts"):
    """取 (pts (xy x y) (xy x y) ...) 的所有坐标。"""
    p = find(node, name)
    if not p:
        return []
    out = []
    for c in p[1:]:
        if isinstance(c, list) and len(c) >= 3 and c[0] == "xy":
            try:
                out.append((float(c[1]), float(c[2])))
            except ValueError:
                pass
    return out


def transform(fx, fy, rot, px, py):
    """把封装内的相对坐标 (px, py) 变换到板级绝对坐标。

    KiCad 的 y 轴向下，角度按视觉顺时针为正，因此旋转矩阵为：

        X = fx + px*cosθ + py*sinθ
        Y = fy - px*sinθ + py*cosθ

    这是计算焊盘真实位置的关键公式，写错会导致"去耦电容离 MCU 20mm"
    这类完全错误的结论。
    """
    a = math.radians(rot)
    ca, sa = math.cos(a), math.sin(a)
    return fx + px * ca + py * sa, fy - px * sa + py * ca


def dist(p, q):
    """两点欧氏距离。"""
    return math.hypot(p[0] - q[0], p[1] - q[1])


def pt_seg_dist(p, a, b):
    """点到线段的距离。"""
    ax, ay = a
    bx, by = b
    px, py = p
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return math.hypot(px - ax, py - ay)
    # 投影参数限制在 [0,1]，保证落在线段内
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def seg_seg_dist(a, b, c, d):
    """两条线段的最小距离（取四个端点到对侧线段的距离最小值）。"""
    return min(
        pt_seg_dist(a, c, d),
        pt_seg_dist(b, c, d),
        pt_seg_dist(c, a, b),
        pt_seg_dist(d, a, b),
    )
