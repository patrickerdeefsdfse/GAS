"""Operator commands. Password input is interactive and never printed or written to a file."""
import argparse
import getpass
import hashlib
import json
import os
from contextlib import closing
from pathlib import Path

from app import account, password_hash, seed
from core import ROOT, audit, connect, initialize, one, require


def publish_a17(db, source):
    from a17_policy import SHA256, company_standard
    from workflow import apply

    with Path(source).open("rb") as document:
        require(hashlib.file_digest(document, "sha256").hexdigest() == SHA256.lower(),
                "A17 原件与已核对的正式文件不一致")
    standard = company_standard()
    previous = one(db, "select version,anchor,rules,active from standard where customer=? and version=?",
                   standard["customer"], standard["version"])
    if previous:
        require(previous["active"] and previous["anchor"] == standard["anchor"]
                and json.loads(previous["rules"]) == standard["rules"],
                "该版本已有不同内容或已归入历史，请核对公司标准版本")
        return False
    require(not one(db, "select version from standard where customer=? and active=1", standard["customer"]),
            "已有其他生效的公司标准，请先核对版本切换")
    apply(db, "standard", standard, {"name":"运维代办：A17 正式启用", "role":"reviewer"})
    return True


def publish_a18(db, source):
    import a18_policy
    from workflow import apply

    with Path(source).open("rb") as document:
        require(hashlib.file_digest(document,"sha256").hexdigest()==a18_policy.SHA256,
                "A18 原件与已核对的正式文件不一致")
    a18_policy.catalogue(source)
    standard=a18_policy.company_standard()
    current=one(db,"select version,anchor,rules from standard where customer=? and active=1",standard["customer"])
    if current and current["version"]==standard["version"]:
        require(current["anchor"]==standard["anchor"] and json.loads(current["rules"])==standard["rules"],
                "已生效的 A18 与受控版本不符，请核对")
        return False
    require(not current or current["version"]=="A17","请先核对当前公司标准，A18 仅自动接替 A17")
    require(not one(db,"select 1 from standard where customer=? and version=?",standard["customer"],standard["version"]),
            "该 A18 版本已归档，请核对版本记录")
    apply(db,"standard",standard,{"name":"运维代办：A18 正式启用","role":"reviewer"})
    return True


def update_account(db, name, command, password=None):
    current = one(db, "select enabled,role from account where name=?", name)
    require(current, "账号不存在")
    if command == "set-password":
        salt, digest = password_hash(password, minimum=6 if current["role"]=="supplier_portal" else 12)
        db.execute("""update account set salt=?,digest=?,credential_version=credential_version+1
                      where name=?""", (salt, digest, name))
    elif command in ("enable", "disable"):
        enabled = int(command == "enable")
        if current["enabled"] == enabled:
            return
        db.execute("update account set enabled=?,credential_version=credential_version+1 where name=?", (enabled,name))
    else:
        raise ValueError("账号操作无效")
    audit(db, "服务器账号管理", command, {"name": name})


def configure_supplier_portal(db, name, password):
    current = one(db, "select name from account where name=?", name)
    if current:
        salt, digest = password_hash(password, minimum=6)
        db.execute("""update account set role='supplier_portal',supplier='',enabled=1,
                      salt=?,digest=?,credential_version=credential_version+1 where name=?""",
                   (salt,digest,name))
    else:
        account(db, name, password, "supplier_portal")
    audit(db, "服务器账号管理", "configure-supplier-portal", {"name":name,"role":"supplier_portal"})


def new_password(minimum=12):
    password = getpass.getpass(f"设置工作台密码（至少{minimum}位）: ")
    if password != getpass.getpass("再次输入: "):
        raise SystemExit("两次输入不同")
    return password


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    users = commands.add_parser("add-user")
    users.add_argument("name")
    users.add_argument("--role", choices=["reviewer", "supplier", "reader", "integration", "supplier_portal"], required=True)
    users.add_argument("--supplier", default="")
    for command in ("enable", "disable", "set-password"):
        commands.add_parser(command).add_argument("name")
    portal = commands.add_parser("configure-supplier-portal")
    portal.add_argument("name", nargs="?", default="admin")
    sample = commands.add_parser("import-prototype")
    sample.add_argument("zip_path")
    commands.add_parser("import-rohs-catalog", help="导入 RoHS 豁免申报参考清单，保留现有条款及状态")
    commands.add_parser("publish-a17", help="校验指定的 A17 原件并启用公司认证依据")
    commands.add_parser("publish-a18", help="核对 A18 受控原件，将第一阶段认证依据从 A17 更新为 A18")
    commands.add_parser("import-customer-layouts", help="安装已验证的客户样表，保留现有生效版本")
    args = parser.parse_args()
    database = os.environ.get("ENV_DATABASE_URL", str(__import__("pathlib").Path(__file__).parent / "data" / "workbench.sqlite"))
    initialize(database)
    password = None
    if args.command == "configure-supplier-portal":
        password = new_password(minimum=6)
    elif args.command == "add-user":
        password = new_password(minimum=6 if args.role=="supplier_portal" else 12)
    elif args.command == "set-password":
        with closing(connect(database)) as db:
            current = one(db, "select role from account where name=?", args.name)
            require(current, "账号不存在")
        password = new_password(minimum=6 if current["role"]=="supplier_portal" else 12)
    with closing(connect(database)) as db, db:
        db.execute("begin immediate")
        if args.command == "add-user":
            if one(db, "select 1 from account where name=?", args.name):
                raise SystemExit("账号已存在")
            account(db, args.name, password, args.role, args.supplier)
            audit(db, "服务器账号管理", "add-user", {"name":args.name,"role":args.role,"supplier":args.supplier})
            print("账号已建立")
        elif args.command == "import-prototype":
            seed(db, __import__("pathlib").Path(args.zip_path))
            print("原型料号及材料拆分已导入，状态为草稿，等待补全及审核")
        elif args.command == "publish-a17":
            source = os.environ.get("ENV_A17_REFERENCE") or ROOT/"references"/"standard-a17.pdf"
            print("公司 A17 标准已启用" if publish_a17(db, source) else "公司 A17 标准已启用且内容一致")
        elif args.command == "publish-a18":
            from a18_policy import reference_path
            print("公司 A18 标准已启用" if publish_a18(db,reference_path()) else "公司 A18 标准已启用且内容一致")
        elif args.command == "import-customer-layouts":
            from customer_layouts import install
            installed=install(db,"运维代办：客户模板初始化")
            print(f"新增 {len(installed)} 个客户模板："+"、".join(installed))
        elif args.command == "import-rohs-catalog":
            from rohs_catalog import import_rohs_catalog
            result = import_rohs_catalog(db)
            print(f"共 {result['total']} 条，新增可选 {result['inserted_selectable']} 条，保留现有 {result['existing_preserved']} 条")
        elif args.command == "configure-supplier-portal":
            configure_supplier_portal(db, args.name, password)
            print("供应商共享入口已配置")
        else:
            update_account(db, args.name, args.command, password)
            print("账号设置已保存")


if __name__ == "__main__":
    main()
