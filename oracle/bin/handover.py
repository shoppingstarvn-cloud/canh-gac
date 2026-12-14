#!/usr/bin/env python3
"""Bàn giao máy: chép KHÓA + BIẾN MÔI TRƯỜNG + ĐƯỜNG HẦM từ máy cũ sang máy mới, không cần SSH, không qua tay người.

Dùng khi đổi máy (vd máy cầu nối E5 → máy A1 miễn phí vĩnh viễn). Máy mới nhận đúng khóa cũ nên:
  - khóa triển khai đã lắp trên GitHub vẫn dùng được (không phải lắp lại),
  - biến môi trường kín đã có (không cần đường chuyển kín trên Vercel nữa),
  - cùng một đường hầm Cloudflare → 2 máy cùng phục vụ, tắt máy cũ là xong, không gián đoạn.

Điều khiển bằng tệp oracle/handover/<vm>.json trong repo hạ tầng:
  {"id": "2027-01-02a",                       # đổi id = bàn giao lần mới
   "from": "smai-vm1", "to": "smai-a1-vm1",   # tên máy trong Oracle
   "from_pub": "<khóa công khai kín của máy CŨ>",   # chống giả mạo: gói phải chứa đúng khóa riêng ứng với khóa này
   "to_pub":   "<khóa công khai kín của máy MỚI>",  # gói được mã hóa tới khóa này
   "from_url": "http://<IP riêng máy cũ>/handover-vm1.json"}

Máy cũ (tên == from): đóng gói → mã hóa tới to_pub → đặt ở trang trạng thái (chỉ máy mới giải được).
Máy mới (tên == to): tải gói → giải mã → kiểm khóa cũ khớp from_pub → bung đúng các thư mục cho phép.
Gói KHÔNG chứa mã nguồn, không chứa nhật ký.
"""
import base64, io, json, os, tarfile, time, urllib.request

INFO = b'smai-handover-v1'
# Đường dẫn được bàn giao (tương đối so với gốc '/').
ALLOW = ('srv/keys', 'srv/env', 'root/.cloudflared', 'etc/smai/tunnel.json', 'srv/state/routed.json')
NODE_UID = 1000


def _b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b'=').decode()


def _unb64u(s):
    return base64.urlsafe_b64decode(s + '=' * (-len(s) % 4))


def instance_name():
    req = urllib.request.Request('http://169.254.169.254/opc/v2/instance/displayName',
                                 headers={'Authorization': 'Bearer Oracle'})
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.read().decode().strip()


def pub_of(priv_raw):
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    from cryptography.hazmat.primitives import serialization as S
    k = X25519PrivateKey.from_private_bytes(priv_raw)
    return _b64u(k.public_key().public_bytes(S.Encoding.Raw, S.PublicFormat.Raw))


def seal(data, to_pub):
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    from cryptography.hazmat.primitives import hashes, serialization as S
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    to_raw = _unb64u(to_pub)
    if len(to_raw) != 32:
        raise ValueError('to_pub sai')
    eph = X25519PrivateKey.generate()
    epk = eph.public_key().public_bytes(S.Encoding.Raw, S.PublicFormat.Raw)
    shared = eph.exchange(X25519PublicKey.from_public_bytes(to_raw))
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=epk + to_raw, info=INFO).derive(shared)
    iv = os.urandom(12)
    ct = AESGCM(key).encrypt(iv, data, None)
    return {'v': 1, 'epk': _b64u(epk), 'iv': _b64u(iv), 'ct': _b64u(ct)}


def unseal(pkg, priv_raw):
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    from cryptography.hazmat.primitives import hashes, serialization as S
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    priv = X25519PrivateKey.from_private_bytes(priv_raw)
    me = priv.public_key().public_bytes(S.Encoding.Raw, S.PublicFormat.Raw)
    epk = _unb64u(pkg['epk'])
    shared = priv.exchange(X25519PublicKey.from_public_bytes(epk))
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=epk + me, info=INFO).derive(shared)
    return AESGCM(key).decrypt(_unb64u(pkg['iv']), _unb64u(pkg['ct']), None)


def _allowed(name):
    if name.startswith('/') or '..' in name.split('/'):
        return False
    return any(name == a or name.startswith(a + '/') for a in ALLOW)


def make_tar(root='/'):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as t:
        for rel in ALLOW:
            p = os.path.join(root, rel)
            if os.path.exists(p):
                t.add(p, arcname=rel, recursive=True)
    return buf.getvalue()


def extract_tar(data, root='/'):
    """Bung gói: chỉ tệp thường + thư mục, chỉ trong các đường dẫn cho phép."""
    n = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as t:
        members = t.getmembers()
        for m in members:
            if not _allowed(m.name) or not (m.isfile() or m.isdir()):
                raise ValueError(f'gói có mục không cho phép: {m.name[:80]}')
        for m in members:
            dest = os.path.join(root, m.name)
            if m.isdir():
                os.makedirs(dest, mode=0o700, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(dest), mode=0o700, exist_ok=True)
            tmp = dest + '.handover-tmp'
            with t.extractfile(m) as src, open(tmp, 'wb') as out:
                out.write(src.read())
            os.chmod(tmp, m.mode & 0o700)
            os.replace(tmp, dest)
            n += 1
    return n


def _fix_env_perms(root):
    d = os.path.join(root, 'srv/env')
    if not os.path.isdir(d):
        return
    try:
        os.chmod(d, 0o750)
        for f in os.listdir(d):
            p = os.path.join(d, f)
            os.chown(p, 0, NODE_UID)
            os.chmod(p, 0o640)
    except PermissionError:
        pass  # chạy thử không phải root


def run(cfg_path, vm, status_dir, keys_dir, state_dir, root='/', me=None):
    """Trả về chuỗi trạng thái ngắn (hiện trên trang trạng thái) hoặc None nếu không có bàn giao."""
    cfg = None
    try:
        cfg = json.load(open(cfg_path))
    except FileNotFoundError:
        pass
    out_file = os.path.join(status_dir, f'handover-{vm}.json')
    if not cfg:
        if os.path.exists(out_file):
            os.remove(out_file)
        return None
    me = me or instance_name()
    hid = str(cfg.get('id', ''))
    if me == cfg.get('from'):
        old = json.load(open(out_file)) if os.path.exists(out_file) else {}
        if old.get('id') == hid:
            return f'đã đóng gói bàn giao {hid} cho {cfg.get("to")}'
        priv = open(os.path.join(keys_dir, 'sealed.key'), 'rb').read()
        if cfg.get('from_pub') and pub_of(priv) != cfg['from_pub']:
            return 'from_pub không khớp máy này — không đóng gói'
        pkg = seal(make_tar(root), cfg['to_pub'])
        pkg.update(id=hid, at=time.strftime('%Y-%m-%d %H:%M:%S'))
        tmp = out_file + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(pkg, f)
        os.chmod(tmp, 0o644)
        os.replace(tmp, out_file)
        return f'đã đóng gói bàn giao {hid} cho {cfg.get("to")}'
    if me == cfg.get('to'):
        done_p = os.path.join(state_dir, 'handover-done.json')
        done = json.load(open(done_p)) if os.path.exists(done_p) else {}
        if done.get('id') == hid:
            return f'đã nhận bàn giao {hid} lúc {done.get("at")}'
        req = urllib.request.Request(cfg['from_url'], headers={'Cache-Control': 'no-cache'})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                pkg = json.loads(r.read().decode())
        except Exception as e:
            return f'chờ gói bàn giao từ máy cũ ({type(e).__name__})'
        if pkg.get('id') != hid:
            return 'chờ máy cũ đóng gói đúng lần bàn giao'
        my_priv_p = os.path.join(keys_dir, 'sealed.key')
        data = unseal(pkg, open(my_priv_p, 'rb').read())
        # Kiểm chống giả mạo TRƯỚC khi bung: gói phải chứa khóa riêng cũ ứng với from_pub.
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as t:
            m = t.getmember('srv/keys/sealed.key')
            old_priv = t.extractfile(m).read()
        if cfg.get('from_pub') and pub_of(old_priv) != cfg['from_pub']:
            return 'gói bàn giao không khớp from_pub — TỪ CHỐI'
        n = extract_tar(data, root)
        _fix_env_perms(root)
        os.makedirs(state_dir, exist_ok=True)
        with open(done_p, 'w') as f:
            json.dump({'id': hid, 'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'files': n}, f)
        return f'đã nhận bàn giao {hid} ({n} tệp)'
    return None
