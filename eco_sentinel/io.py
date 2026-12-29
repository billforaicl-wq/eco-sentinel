"""离线解析路线：设计 JSON 与 BOM CSV 读入。

EDA 接入分两条路线（见 docs 与 eda-api-study）：
- 离线路线（本文件）：解析导出的网表/BOM 文件建图，不直驱编辑器。
- CLI 路线（Mac 冒烟后接入）：经 lceda-pro CLI / MCP 读取运行中
  编辑器的工程数据，映射到同一 Design 结构后复用全部引擎逻辑。
官方文档：.eprj3 是便于第三方工具读写的格式，磁盘改动会自动重载；
但编辑器或 Agent 正在操作时不要同时改文件。离线路线只读导出文件
（网表/BOM 的 JSON/CSV 导出），不碰工程源文件。
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

from .model import ChangeOrder, Design


def _load(path: str | Path, build):
    """读 JSON 并建对象；写坏了报文件名和位置（ValueError），由命令行入口打印成一句话。"""
    try:
        return build(json.loads(Path(path).read_text(encoding="utf-8")))
    except json.JSONDecodeError as e:
        raise ValueError(f"{Path(path).name} 不是合法的 JSON：第 {e.lineno} 行第 {e.colno} 个字符附近") from e
    except KeyError as e:
        raise ValueError(f"{Path(path).name} 缺字段 {e}") from e
    except (AttributeError, TypeError, ValueError) as e:
        raise ValueError(f"{Path(path).name}：{e}") from e


def load_json(path: str | Path):
    return _load(path, lambda data: data)


def load_design(path: str | Path) -> Design:
    return _load(path, Design.from_dict)


def load_change_order(path: str | Path) -> ChangeOrder:
    return _load(path, ChangeOrder.from_dict)


def load_bom_csv(path: str | Path) -> list:
    """读入 BOM CSV（列：ref,part,value,footprint,cost），返回器件字典列表。

    用于把 EDA 导出的 BOM 与设计 JSON 交叉核对成本与料号一致性。
    """
    rows = []
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            rows.append(
                {
                    "ref": row["ref"].strip(),
                    "part": row.get("part", "").strip(),
                    "value": row.get("value", "").strip(),
                    "footprint": row.get("footprint", "").strip(),
                    "cost": float(row.get("cost", 0) or 0),
                }
            )
    return rows


def check_bom_consistency(design: Design, bom_rows: list) -> list:
    """比对设计与 BOM 导出，返回不一致清单（空表 = 一致）。"""
    problems = []
    bom_by_ref = {r["ref"]: r for r in bom_rows}
    for comp in design.components:
        row = bom_by_ref.get(comp.ref)
        if row is None:
            problems.append(f"{comp.ref}: 设计中有器件但 BOM 缺失")
        elif row["part"] != comp.part:
            problems.append(f"{comp.ref}: 料号不一致 设计={comp.part} BOM={row['part']}")
        elif abs(row["cost"] - comp.cost) > 1e-9:
            problems.append(f"{comp.ref}: 成本不一致 设计=¥{comp.cost:.2f} BOM=¥{row['cost']:.2f}")
    design_refs = {c.ref for c in design.components}
    for ref in bom_by_ref:
        if ref not in design_refs:
            problems.append(f"{ref}: BOM 中有器件但设计缺失")
    return problems
