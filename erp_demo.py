"""Synthetic batches for showing the native ERP v1 path without copying legacy records."""

import argparse
import json
import re


PREVIEW_SUPPLIER = "QA-WORKBENCH-PREVIEW"
DEFAULT_NAMESPACE = "QA-ERP-DEMO"
KINDS = ("suppliers", "items", "sources", "bom", "orders")


def demo_batches(namespace=DEFAULT_NAMESPACE):
    """Return the five request bodies in the order ERP should send them."""
    if len(namespace) > 80 or not re.fullmatch(r"QA-[A-Z0-9]+(?:-[A-Z0-9]+)*", namespace):
        raise ValueError("演示前缀须以 QA- 开头，后续只用大写字母、数字与连字符")

    alternate = f"{namespace}-SUP-INACTIVE"
    item_rows = [
        {"item": f"{namespace}-ITEM-001", "description": "ERP 联调演示｜直流输入连接器"},
        {"item": f"{namespace}-ITEM-002", "description": "ERP 联调演示｜控制板绝缘支架"},
        {"item": f"{namespace}-ITEM-003", "description": "ERP 联调演示｜检验工装垫片"},
    ]
    main_sources = [
        {"item": row["item"], "supplier": PREVIEW_SUPPLIER, "mpn": f"{namespace}-MPN-{number:03}",
         "brand": "QA-演示电子品牌", "active": True}
        for number, row in enumerate(item_rows, 1)
    ]
    main_sources[2]["exempt"] = "演示免触发｜检验工装不进入该项目交付"
    source_rows = [*main_sources,
                   {**main_sources[0], "supplier": alternate, "mpn": f"{namespace}-MPN-ALT",
                    "brand": "QA-演示备用品牌", "active": False}]

    # FLOW in the legacy sample does not include a purchase order number or line.
    # The synthetic orders below illustrate the stable keys supplied by a new ERP caller.
    order_rows = [
        {**{key: source[key] for key in ("item", "supplier", "mpn", "brand")},
         "event_id": f"{namespace}-EVENT-{line:04}", "order_no": f"{namespace}-PO-001", "line": f"{line:04}"}
        for line, source in enumerate([*source_rows, main_sources[0]], 1)
    ]
    groups = {
        "suppliers": [
            {"code": PREVIEW_SUPPLIER, "name": "内部试用供应商｜ERP 联调演示", "active": True,
             "address": "演示地区／地址样例", "source_version": 1},
            {"code": alternate, "name": "ERP 联调演示｜备用供货商（已停用）", "active": False,
             "address": "演示地区／备用地点", "source_version": 1},
        ],
        "items": item_rows,
        "sources": source_rows,
        "bom": [{"project": f"{namespace}-PROJECT-001", "bom": f"{namespace}-BOM-001", "version": "V1",
                 "source_version": 1, "items": [row["item"] for row in item_rows]}],
        "orders": order_rows,
    }
    return {kind: {"batch_id": f"{namespace}-V1-{kind.upper()}", "records": records}
            for kind, records in groups.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=KINDS, help="Output one ready-to-POST request body")
    parser.add_argument("--namespace", default=DEFAULT_NAMESPACE, help="Give test item, batch and order IDs a distinct QA prefix")
    args = parser.parse_args()
    try:
        batches = demo_batches(args.namespace)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(batches[args.kind] if args.kind else batches, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
