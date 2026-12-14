#!/usr/bin/env python3
"""Giải mã gói biến môi trường "chuyển kín" bằng khóa riêng X25519 của máy này.

Dùng:  unseal.py <khoa_rieng.key> <goi.json> <dau_ra.json>
- Khóa riêng: 32 byte thô (do keys.py tạo), chỉ root đọc được.
- Đầu ra: JSON {TEN: GIA_TRI}, quyền 0640. KHÔNG in giá trị ra màn hình.
"""
import base64, json, os, sys
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

INFO = b"smai-sealed-env-v1"


def b64u(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def unseal(priv_raw: bytes, pkg: dict) -> dict:
    if pkg.get("v") != 1:
        raise SystemExit("goi khong dung phien ban")
    priv = X25519PrivateKey.from_private_bytes(priv_raw)
    vm_raw = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    epk = b64u(pkg["epk"])
    shared = priv.exchange(X25519PublicKey.from_public_bytes(epk))
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=epk + vm_raw, info=INFO).derive(shared)
    pt = AESGCM(key).decrypt(b64u(pkg["iv"]), b64u(pkg["ct"]) + b64u(pkg["tag"]), None)
    data = json.loads(pt.decode("utf-8"))
    if not isinstance(data, dict):
        raise SystemExit("noi dung khong hop le")
    return {str(k): str(v) for k, v in data.items()}


def main():
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    priv_raw = open(sys.argv[1], "rb").read()
    pkg = json.load(open(sys.argv[2], encoding="utf-8"))
    env = unseal(priv_raw, pkg)
    tmp = sys.argv[3] + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(env, f, ensure_ascii=False)
    os.replace(tmp, sys.argv[3])
    print(f"OK {len(env)} bien")


if __name__ == "__main__":
    main()
