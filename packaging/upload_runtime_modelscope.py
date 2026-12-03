#!/usr/bin/env python3
"""把运行时归档上传到魔搭（ModelScope）数据集仓库。

用法：
  PYTHONPATH=/tmp/mslib .buildenv/bin/python packaging/upload_runtime_modelscope.py \
      --token <ModelScope 访问令牌> \
      --file resources/runtime.tar.gz \
      --name runtime-macos.tar.gz \
      --repo jianpu-runtime

令牌获取：https://www.modelscope.cn/my/myaccesstoken
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--token", required=True)
    ap.add_argument("--file", default="resources/runtime.tar.gz")
    ap.add_argument("--name", default="runtime-macos.tar.gz")
    ap.add_argument("--repo", default="jianpu-assistant-runtime")
    ap.add_argument("--namespace", default="", help="数据集所属用户名，默认取令牌账号（如 panghu01）")
    ap.add_argument("--private", action="store_true", help="默认公开，加此参数则私有")
    args = ap.parse_args()

    from modelscope.hub.api import HubApi

    src = Path(args.file).resolve()
    if not src.is_file():
        raise SystemExit(f"找不到归档：{src}")

    api = HubApi(token=args.token)
    user = args.namespace
    if not user:
        info = api.whoami()
        user = getattr(info, "username", None) or getattr(info, "name", None)
    if not user:
        raise SystemExit("无法解析用户名，请用 --namespace 指定")
    repo_id = f"{user}/{args.repo}"
    print(f"账号：{user}  仓库：{repo_id}  文件：{src.name} ({src.stat().st_size/1e6:.1f} MB)")

    if not api.repo_exists(repo_id, repo_type="dataset"):
        print("创建数据集仓库…")
        api.create_dataset(
            dataset_name=args.repo,
            namespace=user,
            chinese_name="简谱助手运行时",
            license="Apache License 2.0",
            visibility=1 if args.private else 5,
            description="简谱助手音频转谱工具的 Python 运行时（PyTorch/Transformers），供桌面端首次启动下载。",
        )
    else:
        print("仓库已存在，直接上传")

    print("上传中，请稍候…")
    api.upload_file(
        path_or_fileobj=str(src),
        path_in_repo=args.name,
        repo_id=repo_id,
        repo_type="dataset",
    )
    url = f"https://www.modelscope.cn/datasets/{repo_id}/resolve/master/{args.name}"
    print("上传完成")
    print("下载地址：" + url)
    print("下一步：")
    print(f"  .buildenv/bin/python packaging/make_manifest.py --archive {args.file} "
          f"--platform macos --name {args.name} --url {url}")


if __name__ == "__main__":
    sys.exit(main())
