#!/usr/bin/env python3
"""调用 Seedream（OpenAI 兼容接口）生成一张图并下载到本地。

用法：
    SEEDREAM_API_KEY=sk-... python3 tools/seedream_gen.py <prompt> <out.jpg> [size]

- 密钥只从环境变量读，不写入仓库。
- 返回 url 下载后直接保存；失败时打印完整响应便于排查。
"""
from __future__ import annotations

import json
import os
import ssl
import sys
import urllib.request

BASE = os.environ.get("SEEDREAM_BASE_URL", "https://token.ai-galaxy.com/v1")
MODEL = os.environ.get("SEEDREAM_MODEL", "doubao-seedream-5-5-261028")


def _ssl_context() -> ssl.SSLContext:
    """python.org 版 Python 不带系统根证书，优先用 certifi；其次用系统 /etc/ssl/cert.pem。"""
    try:
        import certifi  # type: ignore
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context(cafile="/etc/ssl/cert.pem" if os.path.exists("/etc/ssl/cert.pem") else None)


_SSL = _ssl_context()


def post_json(url: str, payload: dict, headers: dict, timeout: int = 150):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout, context=_SSL) as r:
        return json.loads(r.read())


def download(url: str, out: str):
    with urllib.request.urlopen(url, timeout=120, context=_SSL) as r, open(out, "wb") as f:
        f.write(r.read())


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(2)
    prompt, out = sys.argv[1], sys.argv[2]
    size = sys.argv[3] if len(sys.argv) > 3 else "2K"
    key = os.environ.get("SEEDREAM_API_KEY")
    if not key:
        sys.exit("SEEDREAM_API_KEY 未设置")
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    payload = {"model": MODEL, "prompt": prompt, "size": size,
               "response_format": "url", "watermark": False}
    try:
        data = post_json(f"{BASE}/images/generations", payload, headers)
    except urllib.error.HTTPError as e:
        sys.exit(f"HTTP {e.code}: {e.read().decode(errors='replace')[:800]}")
    if "data" not in data:
        sys.exit(f"unexpected response: {json.dumps(data, ensure_ascii=False)[:800]}")
    item = data["data"][0]
    download(item["url"], out)
    print(f"saved {out}  size={item.get('size')}  usage={data.get('usage')}")


if __name__ == "__main__":
    main()
