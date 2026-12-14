"""Validate the IAM feed or apply it exclusively to iam_directory_* tables."""
import argparse
import json
import os
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from database import connect
from iam_directory import DirectoryClient, DirectoryError, collect, install, synchronize


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--apply", action="store_true", help="Store the validated directory snapshot")
    action.add_argument("--init-only", action="store_true", help="Create the dedicated cache tables only")
    parser.add_argument("--full", action="store_true", help="Refresh all supplied accounts")
    parser.add_argument("--page-size", type=int, default=1000, choices=range(1,1001), metavar="1..1000")
    args = parser.parse_args()
    if args.init_only and args.full:
        parser.error("--init-only does not read an IAM feed")
    try:
        if args.apply or args.init_only:
            database = os.environ.get("ENV_DATABASE_URL")
            if not database:
                raise DirectoryError("未配置目标目录数据库")
            with closing(connect(database)) as db:
                with db:
                    install(db)
                result = ({"schema_ready": True} if args.init_only else
                          synchronize(db, DirectoryClient.from_file().page, full=args.full, size=args.page_size))
        else:
            records, _, pages = collect(DirectoryClient.from_file().page, size=args.page_size)
            result = {"mode": "read_only", "pages": pages, "received": len(records)}
        print(json.dumps(result, ensure_ascii=True))
        return 0
    except DirectoryError as exc:
        print(str(exc), file=sys.stderr)
    except Exception:
        # A connection exception / database trace may contain credentials or personal records.
        print("IAM 目录同步未完成，请核对连接与目录表状态。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
