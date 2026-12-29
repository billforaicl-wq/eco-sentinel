#!/usr/bin/env python3
"""真实大工程案例构建：嘉立创官方 rev3-4layer（提示符徽章）→ 哨兵设计 JSON。

来源（公开、零成本）：https://github.com/easyeda/using-easyeda-cli-to-design-pcb-with-ai
  board/rev3-4layer/pcb/PCB1.epcb2（官方示例工程，294 器件 + U6 二维码）
本脚本只读解析该文件的 PCB 文档段（COMPONENT/ATTR/PAD_NET 记录），
提取位号、器件型号、焊盘-网络连接建图；不写回、不修改工程文件
（编辑器或 Agent 正在操作时不要同时改文件；此处为只读离线解析副本）。

约束与验证账本为我方 2026-12-16 依据器件型号与网络连接所做标注，
非官方结论；参数值由型号编码解码（电阻 5101=5.1kΩ、4701=4.7kΩ、
1002=10kΩ；电容 0402CG200J=20pF；ME6211C33=3.3V 输出），
成本未定价（cost=0，不做 BOM 成本判定）。

用法：python3 tools/build_real_case.py <PCB1.epcb2 路径>
产出：tests/cases/case5_real_rev3_locked/ 与 case6_real_rev3_reverify/
      （design.json / change.json；expected.json 由实跑回执生成后人工核对）
"""
from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 型号编码解码（仅登记可由型号确定的参数，不猜测）
PARAM_DECODE = {
    "0402WGF5101TCE": {"resistance_ohm": 5100},
    "0402WGF4701TCE": {"resistance_ohm": 4700},
    "0402WGF2201TCE": {"resistance_ohm": 2200},
    "0402WGF1002TCE": {"resistance_ohm": 10000},
    "0402CG200J500NT": {"capacitance_pf": 20},
    "CL05B104KO5NNNC": {"capacitance_nf": 100},
    "ME6211C33M5G-N": {"voltage_v": 3.3},
    "HT16K33A-28SOP": {"supply_v": 5.0},
    "ASMD1206-075": {"hold_current_a": 0.75},
    "CH32V203C8T6": {"pin_compatible": True},
    "LSM6DS3TR-C": {"pin_compatible": True},
    "TS-1088-AR02016": {"pin_compatible": True},
}


def parse_docs(path: Path) -> list:
    """工程文件每行是「头||内容|」，像流水账：内容空着是删除标记，同一编号后写的盖掉先写的。
    读不出的行不能悄悄跳过：少读一行，就可能少算一条接线、漏报一处影响。"""
    docs = []
    for i, ln in enumerate(path.read_text(encoding="utf-8-sig").split("\n"), 1):  # splitlines 会把字符串里的 U+2028 当换行
        if not ln.strip():
            continue
        head_s, _, body_s = ln.strip().partition("||")
        try:
            head, body = json.loads(head_s), json.loads(body_s.rstrip("|") or "null")
            if head["type"] == "DOCHEAD":
                docs.append({"head": {**body}, "records": {}})
            elif body is None:
                docs[-1]["records"].pop((head["type"], head["id"]), None)
            else:
                docs[-1]["records"][head["type"], head.get("id", i)] = (head, {**body})
        except (ValueError, TypeError, LookupError):
            raise ValueError(f"{path.name} 第 {i} 行读不出来：文件没存完、没拷完，或者不是嘉立创EDA 的工程文件") from None
    return [{**d, "records": list(d["records"].values())} for d in docs]


def extract_design(pcb_path: Path) -> dict:
    pcb = [d for d in parse_docs(pcb_path) if d["head"].get("docType") == "PCB"][0]
    comps, attrs, padnet = {}, collections.defaultdict(dict), collections.defaultdict(list)
    for head, body in pcb["records"]:
        if head["type"] == "COMPONENT":
            comps[head["id"]] = body
        elif head["type"] == "ATTR":
            attrs[body.get("parentId")][body.get("key")] = body.get("value")
        elif head["type"] == "PAD_NET":
            pid = json.loads(head["id"])
            if body.get("padNet"):
                padnet[pid[1]].append((pid[2], body["padNet"]))

    components, nets = [], collections.defaultdict(list)
    for cid, body in comps.items():
        ref = attrs[cid].get("Designator", "")
        part = json.loads(body["attrs"].get("DeviceName") or "{}").get("name", "")
        components.append({
            "ref": ref, "part": part, "value": part,
            "footprint": attrs[cid].get("Footprint", ""),
            "cost": 0.0,
            "params": dict(PARAM_DECODE.get(part, {})),
        })
        for pad, net in sorted(padnet.get(cid, [])):
            nets[net].append({"ref": ref, "pin": pad})
    components.sort(key=lambda c: c["ref"])
    return {
        "approvers": ["Bill"],  # 人工签核名单（豁免 approver 须在名单内）
        "name": "prompt-badge-rev3-4layer（嘉立创官方示例工程）",
        "version": "rev3-4layer",
        "components": components,
        "nets": [{"name": n, "pins": nets[n]} for n in sorted(nets)],
        "constraints": CONSTRAINTS,
        "verifications": VERIFICATIONS,
    }


ANN = "我方标注 2026-12-16：依据器件型号与网络连接登记，非官方结论"
CONSTRAINTS = [
    {"id": "C-PWR-3V3", "level": "locked",
     "description": "3V3 电源轨锁定 3.3V±5%（U4 ME6211C33 输出，CH32V203/IMU 供电规格）",
     "rule": {"type": "param_equals", "ref": "U4", "param": "voltage_v", "value": 3.3, "tol": 0.165},
     "evidence": ANN},
    {"id": "C-IF-J1", "level": "locked",
     "description": "J1 USB-C 连接器型号锁定（结构开孔与供电/通信接口已定版）",
     "rule": {"type": "part_locked", "ref": "J1", "part": "TYPE-C 16PIN 2MD(073)"},
     "evidence": ANN},
    {"id": "C-FUSE-F1", "level": "locked",
     "description": "F1 自恢复保险丝 ASMD1206-075（0.75A）锁定（USB 供电保护定版）",
     "rule": {"type": "part_locked", "ref": "F1", "part": "ASMD1206-075"},
     "evidence": ANN},
    {"id": "C-I2C-PULLUP", "level": "adjustable",
     "description": "I2C 上拉电阻 R3/R4/R5/R6 建议 1.7k–10kΩ（HT16K33A 总线，上拉接 5V 轨，按 5.5V 上限 Rp(min)=(5.5-0.4)/3mA=1.7kΩ）",
     "rule": {"type": "param_range", "ref": "R3", "refs": ["R3", "R4", "R5", "R6"], "param": "resistance_ohm", "min": 1700, "max": 10000},
     "evidence": ANN},
    {"id": "C-OSC-CAP", "level": "adjustable",
     "description": "晶振负载电容 C7/C8 建议 15–25pF（12MHz 晶振 Y1）",
     "rule": {"type": "param_range", "ref": "C7", "refs": ["C7", "C8"], "param": "capacitance_pf", "min": 15, "max": 25},
     "evidence": ANN},
]

VERIFICATIONS = [
    {"id": "V-PWR-3V3", "name": "3V3 电源轨稳压（U4 ME6211C33）", "status": "pass",
     "depends_on": {"components": ["U4", "C6", "C14"], "nets": ["3V3"]},
     "check": {"type": "rail_voltage", "ref": "U4", "param": "voltage_v", "value": 3.3, "tol": 0.165},
     "evidence": ANN},
    {"id": "V-PWR-5V", "name": "5V 轨供电（VBUS→F1→5V，HT16K33A×2）", "status": "pass",
     "depends_on": {"components": ["F1", "U2", "U3"], "nets": ["VBUS", "5V"]},
     "check": {"type": "param_range", "ref": "U2", "param": "supply_v", "min": 4.5, "max": 5.5},
     "evidence": ANN},
    {"id": "V-USB-CC", "name": "USB-C CC 下拉 5.1kΩ（R1/R2）", "status": "pass",
     "depends_on": {"components": ["J1", "R1", "R2"], "nets": ["CC1", "CC2"]},
     "check": {"type": "param_range", "ref": "R1", "refs": ["R1", "R2"], "param": "resistance_ohm", "min": 4750, "max": 5250},
     "evidence": ANN},
    {"id": "V-I2C1", "name": "I2C1 总线上拉（R3/R4→U2 左半屏）", "status": "pass",
     "depends_on": {"components": ["R3", "R4", "U2"], "nets": ["SDA1", "SCL1"]},
     "check": {"type": "param_range", "ref": "R3", "refs": ["R3", "R4"], "param": "resistance_ohm", "min": 1700, "max": 10000},
     "evidence": ANN},
    {"id": "V-I2C2", "name": "I2C2 总线上拉（R5/R6→U3 右半屏）", "status": "pass",
     "depends_on": {"components": ["R5", "R6", "U3"], "nets": ["SDA2", "SCL2"]},
     "check": {"type": "param_range", "ref": "R5", "refs": ["R5", "R6"], "param": "resistance_ohm", "min": 1700, "max": 10000},
     "evidence": ANN},
    {"id": "V-OSC", "name": "12MHz 晶振负载电容（Y1/C7/C8）", "status": "pass",
     "depends_on": {"components": ["Y1", "C7", "C8"], "nets": ["OSC_IN", "OSC_OUT"]},
     "check": {"type": "param_range", "ref": "C7", "refs": ["C7", "C8"], "param": "capacitance_pf", "min": 15, "max": 25},
     "evidence": ANN},
    {"id": "V-LED-L", "name": "左半屏 LED 矩阵驱动（U2 HT16K33A，LROW/COL0-15）", "status": "pass",
     "depends_on": {"components": ["U2"],
                    "nets": [f"LROW{i}" for i in range(8)] + [f"COL{i}" for i in range(16)]},
     "check": {"type": "param_range", "ref": "U2", "param": "supply_v", "min": 4.5, "max": 5.5},
     "evidence": ANN},
    {"id": "V-LED-R", "name": "右半屏 LED 矩阵驱动（U3 HT16K33A，RROW/COL16-31）", "status": "pass",
     "depends_on": {"components": ["U3"],
                    "nets": [f"RROW{i}" for i in range(8)] + [f"COL{i}" for i in range(16, 32)]},
     "check": {"type": "param_range", "ref": "U3", "param": "supply_v", "min": 4.5, "max": 5.5},
     "evidence": ANN},
    {"id": "V-IMU", "name": "IMU SPI 接口（U5 LSM6DS3TR-C↔U1）", "status": "pass",
     "depends_on": {"components": ["U5", "U1"],
                    "nets": ["IMU_CS", "IMU_SCK", "IMU_MISO", "IMU_MOSI", "IMU_INT1", "IMU_INT2"]},
     "check": {"type": "pin_compatible", "ref": "U5"},
     "evidence": ANN},
    {"id": "V-MCU", "name": "主控接口（U1 CH32V203：USB/SWD/NRST）", "status": "pass",
     "depends_on": {"components": ["U1"], "nets": ["USB_DP", "USB_DM", "SWDIO", "SWCLK", "NRST"]},
     "check": {"type": "pin_compatible", "ref": "U1"},
     "evidence": ANN},
    {"id": "V-BOOT", "name": "启动配置下拉 10kΩ（R8/R9 BOOT0/BOOT1）", "status": "pass",
     "depends_on": {"components": ["R8", "R9", "SW2"], "nets": ["BOOT0", "BOOT1"]},
     "check": {"type": "param_range", "ref": "R8", "refs": ["R8", "R9"], "param": "resistance_ohm", "min": 9000, "max": 11000},
     "evidence": ANN},
    {"id": "V-KEY", "name": "按键接口（SW1 复位/SW3 功能键）", "status": "pass",
     "depends_on": {"components": ["SW1", "SW3"], "nets": ["KEY", "NRST"]},
     "check": {"type": "pin_compatible", "ref": "SW3"},
     "evidence": ANN},
    {"id": "V-DECOUPLE-3V3", "name": "3V3 去耦电容 C10 容值（100nF 标称）", "status": "pass",
     "depends_on": {"components": ["C10"], "nets": ["3V3"]},
     "check": {"type": "param_range", "ref": "C10", "refs": ["C10"],
               "param": "capacitance_nf", "min": 47, "max": 1000},
     "evidence": "我方标注 2026-12-22：C10 并联 3V3 去耦，容值减小（去耦削弱）须签核，同值/加大不锁（Claude 终审 case7 误拦修复）"},
]

CASES = {
    "case5_real_rev3_locked": {
        "id": "ECO-REAL-001",
        "description": "AI 建议统一供电电压：稳压器 U4 由 ME6211C33（3.3V）换成 5.0V 变体 ME6211C50",
        "changes": [{
            "type": "part_replace", "ref": "U4",
            "new_part": "ME6211C50M5G-N",
            "new_params": {"voltage_v": 5.0},
            "affects_nets": ["3V3", "5V"],
        }],
        "waivers": [],
    },
    "case6_real_rev3_reverify": {
        # 换料案例（Claude 第二轮新 P0-3）：只改参数值不改料号，
        # BOM 仍采购 4.7k；必须 R3/R4 一起换 2.2k 料号（SDA/SCL 成对）。
        "id": "ECO-REAL-002",
        "description": "I2C1 上拉电阻 R3 R4 由 4.7kΩ 换料为 2.2kΩ（0402WGF2201TCE），改善 SDA1/SCL1 上升沿",
        "changes": [
            {"type": "part_replace", "ref": "R3", "new_part": "0402WGF2201TCE",
             "new_params": {"resistance_ohm": 2200},
             "new_footprint": "a2cd2b31b9d65ecb", "affects_nets": ["SDA1"]},
            {"type": "part_replace", "ref": "R4", "new_part": "0402WGF2201TCE",
             "new_params": {"resistance_ohm": 2200},
             "new_footprint": "a2cd2b31b9d65ecb", "affects_nets": ["SCL1"]},
        ],
        "waivers": [],
    },
}


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    design = extract_design(Path(sys.argv[1]))
    print(f"器件 {len(design['components'])}，网络 {len(design['nets'])}，"
          f"约束 {len(design['constraints'])}，验证项 {len(design['verifications'])}")
    for case, order in CASES.items():
        out = ROOT / "tests" / "cases" / case
        out.mkdir(parents=True, exist_ok=True)
        (out / "design.json").write_text(
            json.dumps(design, ensure_ascii=False, indent=1), encoding="utf-8")
        (out / "change.json").write_text(
            json.dumps(order, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"已写入 {out}")
    # case7（C10 触锁）与前两例共用同一份设计，变更单手写在案例目录里
    case7 = ROOT / "tests" / "cases" / "case7_real_rev3_chain_lock" / "design.json"
    case7.write_text(json.dumps(design, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"已写入 {case7}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
