#!/usr/bin/env python3
"""SMAI Agent — người quản gia tự động của máy Oracle (chạy mỗi phút bằng systemd timer).

Mỗi lượt:
  1. Kéo bản mới của hạ tầng (repo công khai canh-gac, thư mục oracle/).
  2. Bảo đảm có khóa: khóa X25519 "chuyển kín" + khóa triển khai (deploy key) chỉ-đọc cho từng repo.
  3. Với từng app của máy này (apps.json):
       kéo mã (deploy key) → nhận biến môi trường kín (nếu chưa có) → dựng ảnh Docker
       → chạy ở "ô" còn trống (xanh/lục) → kiểm sức khỏe → chuyển Caddy sang ô mới → tắt ô cũ.
     Ô mới hỏng → GIỮ NGUYÊN ô cũ đang chạy (không gián đoạn), ghi lỗi, 30 phút sau mới thử lại.
  4. Cloudflare Tunnel: đường hầm tạm (trycloudflare) để thử, hoặc đường hầm có tên khi đã đăng nhập Cloudflare.
  5. Chạy các việc 1 lần trong oracle/jobs/<máy>/ và oracle/jobs/all/.
  6. Ghi trang trạng thái công khai /srv/status (KHÔNG có bí mật, KHÔNG có nhật ký chạy của app).
"""
import base64, fcntl, hashlib, json, os, re, shutil, subprocess, sys, time, traceback, urllib.request

INFRA = '/srv/infra'
ORA = INFRA + '/oracle'
KEYS = '/srv/keys'
SRC = '/srv/src'
ENVD = '/srv/env'
STATE = '/srv/state'
LOGS = '/srv/logs'
STATUS = '/srv/status'
CADDY = '/srv/caddy'
CF_DIR = '/root/.cloudflared'
LOCAL_PROXY = 8088
RETRY_FAILED_SEC = 1800
NODE_UID = 1000

T0 = time.time()
LOG = open('/var/log/smai-agent.log', 'a', buffering=1)


def log(*a):
    LOG.write(time.strftime('%Y-%m-%d %H:%M:%S ') + ' '.join(str(x) for x in a) + '\n')


def sh(cmd, timeout=300, check=True, env=None, capture=True, cwd=None):
    r = subprocess.run(cmd, shell=isinstance(cmd, str), timeout=timeout, env=env, cwd=cwd,
                       stdout=subprocess.PIPE if capture else None, stderr=subprocess.STDOUT if capture else None, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f'lệnh lỗi ({r.returncode}): {cmd if isinstance(cmd, str) else " ".join(cmd)}\n{(r.stdout or "")[-1500:]}')
    return (r.stdout or '').strip()


def jload(p, d=None):
    try:
        with open(p, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return d


def jsave(p, obj, mode=0o644):
    tmp = p + '.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def b64u(b):
    return base64.urlsafe_b64encode(b).decode().rstrip('=')


# ───────────────────────── 1. Hạ tầng ─────────────────────────
def pull_infra():
    try:
        sh(f'git -C {INFRA} fetch -q --depth 20 origin main', timeout=60)
        sh(f'git -C {INFRA} reset -q --hard origin/main', timeout=30)
    except Exception as e:
        log('kéo hạ tầng lỗi:', e)
    return sh(f'git -C {INFRA} rev-parse --short HEAD', check=False)


def sync_units():
    changed = False
    for f in os.listdir(ORA + '/systemd'):
        src, dst = f'{ORA}/systemd/{f}', f'/etc/systemd/system/{f}'
        if not os.path.exists(dst) or open(src).read() != open(dst).read():
            shutil.copyfile(src, dst)
            changed = True
    if changed:
        sh('systemctl daemon-reload', check=False)


# ───────────────────────── 2. Khóa ─────────────────────────
def sealed_pub():
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    from cryptography.hazmat.primitives import serialization as S
    p = KEYS + '/sealed.key'
    if not os.path.exists(p):
        k = X25519PrivateKey.generate()
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as f:
            f.write(k.private_bytes(S.Encoding.Raw, S.PrivateFormat.Raw, S.NoEncryption()))
    k = X25519PrivateKey.from_private_bytes(open(p, 'rb').read())
    return b64u(k.public_key().public_bytes(S.Encoding.Raw, S.PublicFormat.Raw))


def deploy_key(repo, vm):
    d = KEYS + '/deploy'
    os.makedirs(d, mode=0o700, exist_ok=True)
    p = f'{d}/{repo}'
    if not os.path.exists(p):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization as S
        k = Ed25519PrivateKey.generate()
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as f:
            f.write(k.private_bytes(S.Encoding.PEM, S.PrivateFormat.OpenSSH, S.NoEncryption()))
        pub = k.public_key().public_bytes(S.Encoding.OpenSSH, S.PublicFormat.OpenSSH).decode()
        with open(p + '.pub', 'w') as f:
            f.write(f'{pub} oracle-{vm}-{repo}\n')
    return open(p + '.pub').read().strip()


def ssh_config(repos):
    os.makedirs('/root/.ssh', mode=0o700, exist_ok=True)
    lines = []
    for r in sorted(repos):
        lines += [f'Host gh-{r}', '  HostName github.com', '  User git', f'  IdentityFile {KEYS}/deploy/{r}',
                  '  IdentitiesOnly yes', '  StrictHostKeyChecking yes', '  UserKnownHostsFile /root/.ssh/known_hosts_github', '']
    txt = '\n'.join(lines)
    p = '/root/.ssh/config'
    if not os.path.exists(p) or open(p).read() != txt:
        with open(p, 'w') as f:
            f.write(txt)
        os.chmod(p, 0o600)


# ───────────────────────── 3. App ─────────────────────────
def repo_dir(app):
    return f"{SRC}/{app['repo']}@{re.sub(r'[^A-Za-z0-9._-]', '_', app['branch'])}"


def sync_repo(app, org):
    d = repo_dir(app)
    url = f"git@gh-{app['repo']}:{org}/{app['repo']}.git"
    if not os.path.isdir(d + '/.git'):
        if os.path.exists(d):
            shutil.rmtree(d)
        sh(['git', 'clone', '-q', '--depth', '30', '-b', app['branch'], url, d], timeout=600)
    else:
        sh(['git', '-C', d, 'fetch', '-q', '--depth', '30', 'origin', app['branch']], timeout=300)
        sh(['git', '-C', d, 'reset', '-q', '--hard', 'FETCH_HEAD'], timeout=60)
    return sh(['git', '-C', d, 'rev-parse', 'HEAD'])


def env_path(app):
    return f"{ENVD}/{app['id']}.json"


def fetch_env(app, st):
    """Nhận gói biến môi trường "chuyển kín" từ bản đang chạy trên Vercel rồi giải mã bằng khóa riêng của máy."""
    p = env_path(app)
    want = app.get('env_version', 1)
    if app.get('env_local'):  # biến môi trường do chính máy tạo (vd trạm chi hộ lấy từ app khác) — không qua chuyển kín
        if not os.path.exists(p):
            return 'chờ biến môi trường (máy tự tạo)'
        if st.get('env_hash') != file_hash(p):
            st['env_hash'] = file_hash(p)
            st['env_at'] = time.strftime('%Y-%m-%d %H:%M')
            st['env_count'] = len(jload(p, {}) or {})
        return 'ok'
    if os.path.exists(p) and st.get('env_version') == want:
        return 'ok'
    url = app.get('sealed_url')
    if not url:
        return 'thiếu sealed_url'
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'smai-oracle-agent', 'Cache-Control': 'no-cache'})
        with urllib.request.urlopen(req, timeout=25) as r:
            pkg = json.loads(r.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        return f'chờ đường chuyển kín (HTTP {e.code})'
    except Exception as e:
        return f'chưa lấy được gói kín ({type(e).__name__})'
    os.makedirs(ENVD, mode=0o750, exist_ok=True)
    tmp_pkg = f'/run/smai-{app["id"]}-pkg.json'
    with open(tmp_pkg, 'w') as f:
        json.dump(pkg, f)
    try:
        out = sh(['python3', ORA + '/bin/unseal.py', KEYS + '/sealed.key', tmp_pkg, p], timeout=30)
    finally:
        os.remove(tmp_pkg)
    os.chown(p, 0, NODE_UID)
    os.chmod(p, 0o640)
    st['env_version'] = want
    st['env_at'] = time.strftime('%Y-%m-%d %H:%M')
    st['env_count'] = int(re.findall(r'\d+', out)[0]) if re.findall(r'\d+', out) else None
    log(app['id'], 'đã nhận biến môi trường kín:', out)
    return 'ok'


def file_hash(p):
    try:
        return hashlib.sha256(open(p, 'rb').read()).hexdigest()[:12]
    except Exception:
        return 'none'


def spec_hash(app):
    keep = {k: app.get(k) for k in ('port', 'mem', 'env', 'health', 'build_args', 'context', 'no_env') + (('egress',) if app.get('egress') else ())}
    return hashlib.sha256(json.dumps(keep, sort_keys=True).encode()).hexdigest()[:12]


def http_ok(port, path, host=None, timeout=4):
    try:
        req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', headers={'Host': host} if host else {})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return 200 <= r.status < 400
    except Exception:
        return False


def running(name):
    return sh(['docker', 'inspect', '-f', '{{.State.Running}}', name], check=False) == 'true'


def slot_port(app, slot):
    return app['port'] + (0 if slot == 'a' else 1)


def build(app, sha):
    ctx = os.path.join(repo_dir(app), app.get('context', '.'))
    tag = f"smai/{app['id']}:{sha[:12]}"
    cmd = ['nice', '-n', '10', 'docker', 'build', '-t', tag, '--label', f"smai.app={app['id']}", '--label', f'smai.sha={sha}']
    if not app.get('no_env'):
        cmd += ['--secret', f'id=envjson,src={env_path(app)}']
    for k, v in (app.get('build_args') or {}).items():
        cmd += ['--build-arg', f'{k}={v}']
    cmd += [ctx]
    logf = f"{LOGS}/build-{app['id']}.log"
    with open(logf, 'w') as f:
        r = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, timeout=2400, env={**os.environ, 'DOCKER_BUILDKIT': '1'})
    if r.returncode != 0:
        raise RuntimeError('dựng ảnh lỗi — xem ' + logf)
    return tag


def start(app, slot, tag):
    name = f"smai-{app['id']}-{slot}"
    sh(['docker', 'rm', '-f', name], check=False)
    mem = app.get('mem', '512m')
    cmd = ['docker', 'run', '-d', '--name', name, '--restart', 'unless-stopped',
           '--memory', mem, '--log-opt', 'max-size=10m', '--log-opt', 'max-file=3',
           '-p', f'127.0.0.1:{slot_port(app, slot)}:8080', '-e', 'PORT=8080',
           '--label', f"smai.app={app['id']}", '--label', f'smai.slot={slot}']
    if app.get('egress'):
        cmd += ['--network', app['egress']['net']]
    if not app.get('no_env'):
        cmd += ['-e', 'NODE_OPTIONS=--require /run/smai/env-preload.cjs',
                '-v', f'{env_path(app)}:/run/smai/env.json:ro',
                '-v', f'{ORA}/bin/env-preload.cjs:/run/smai/env-preload.cjs:ro']
    for k, v in (app.get('env') or {}).items():
        cmd += ['-e', f'{k}={v}']
    cmd += [tag]
    sh(cmd, timeout=120)
    return name


def wait_healthy(app, slot, secs=150):
    port = slot_port(app, slot)
    host = (app.get('hosts') or [None])[0]
    end = time.time() + secs
    while time.time() < end:
        if http_ok(port, app['health'], host):
            return True
        if not running(f"smai-{app['id']}-{slot}") and time.time() > end - secs + 20:
            return False
        time.sleep(3)
    return False


def private_fail_log(app, slot):
    """Nhật ký lỗi chạy CHỈ lưu trên máy (không đưa lên trang công khai)."""
    try:
        out = sh(['docker', 'logs', '--tail', '80', f"smai-{app['id']}-{slot}"], check=False, timeout=20)
        with open(f"{LOGS}/run-fail-{app['id']}.log", 'w') as f:
            f.write(out)
    except Exception:
        pass


def ensure_egress(app):
    """IP RA cố định riêng cho 1 app (vd trạm chi hộ payOS cần IP nằm trong danh sách IP được phép).
    Máy có thêm 1 IP nội bộ phụ, gắn IP công khai dành riêng (reserved) của Oracle; app chạy trong mạng Docker
    riêng và mọi kết nối ra ngoài của mạng đó được đổi nguồn (SNAT) sang IP phụ → thế giới thấy đúng IP dành riêng.
    Thông số do việc chiho-ip ghi ở tệp egress['file']. Chạy lại mỗi lượt (sau khởi động lại máy vẫn đúng). Trả None khi đã sẵn sàng."""
    eg = app['egress']
    cfg = jload(eg['file'])
    if not cfg or not cfg.get('private_ip') or not cfg.get('iface'):
        return 'chờ IP cố định (máy đang gắn IP dành riêng)'
    ip, dev, pfx = cfg['private_ip'], cfg['iface'], int(cfg.get('prefix') or 24)
    if f' {ip}/' not in sh(['ip', '-4', '-o', 'addr', 'show', 'dev', dev], check=False):
        sh(['ip', 'addr', 'add', f'{ip}/{pfx}', 'dev', dev])
    net, sub = eg['net'], eg['subnet']
    if not sh(['docker', 'network', 'ls', '-q', '--filter', f'name=^{net}$'], check=False):
        sh(['docker', 'network', 'create', '--subnet', sub, net])
    rule = ['-s', sub, '!', '-d', sub, '-j', 'SNAT', '--to-source', ip]
    want = f'-A POSTROUTING -s {sub} ! -d {sub} -j SNAT --to-source {ip}'
    rules = [l for l in sh(['iptables', '-t', 'nat', '-S', 'POSTROUTING'], check=False).splitlines() if l.startswith('-A ')]
    if not rules or rules[0] != want:  # luật của mình phải đứng ĐẦU (trước luật MASQUERADE của Docker)
        for l in rules:
            if f'-s {sub} ' in l and 'SNAT' in l:
                sh(['iptables', '-t', 'nat', '-D'] + l.split()[1:], check=False)
        sh(['iptables', '-t', 'nat', '-I', 'POSTROUTING', '1'] + rule)
        log(app['id'], 'đặt IP ra cố định', cfg.get('public_ip'))
    return None


def check_egress(app, st, name):
    """Hỏi từ BÊN TRONG app xem thế giới thấy IP nào (30 phút/lần) — ghi vào ghi chú công khai (IP không phải bí mật)."""
    if time.time() - st.get('egress_checked', 0) < 1800:
        return
    st['egress_checked'] = time.time()
    want = (jload(app['egress']['file'], {}) or {}).get('public_ip')
    got = sh(['docker', 'exec', name, 'node', '-e',
              "fetch('https://api.ipify.org').then(r=>r.text()).then(t=>console.log(t.trim())).catch(()=>console.log('?'))"],
             check=False, timeout=30).strip().splitlines()
    got = got[-1] if got else '?'
    st['note'] = f'IP ra: {got} ' + ('✅ đúng IP dành riêng' if got == want else f'❌ khác IP dành riêng {want}')


def deploy_app(app, org, st):
    aid = app['id']
    st.setdefault('slot', None)
    try:
        sha = sync_repo(app, org)
    except Exception as e:
        st['state'] = 'chờ khóa triển khai' if 'Permission denied' in str(e) or 'publickey' in str(e) else 'lỗi kéo mã'
        st['note'] = str(e).splitlines()[0][:200]
        return
    st['sha_target'] = sha[:12]
    if not app.get('no_env'):
        r = fetch_env(app, st)
        if r != 'ok':
            st['state'] = r
            return
    if app.get('egress'):
        r = ensure_egress(app)
        if r:
            st['state'] = r
            return
    desired = f"{sha[:12]}:{file_hash(env_path(app)) if not app.get('no_env') else '-'}:{spec_hash(app)}"
    cur = st.get('slot')
    if st.get('desired') == desired and cur and running(f'smai-{aid}-{cur}'):
        st['state'] = 'đang chạy'
        st['healthy'] = http_ok(slot_port(app, cur), app['health'], (app.get('hosts') or [None])[0])
        if app.get('egress'):
            check_egress(app, st, f'smai-{aid}-{cur}')
        return
    if st.get('failed') == desired and time.time() - st.get('failed_at', 0) < RETRY_FAILED_SEC:
        st['state'] = 'bản mới lỗi — giữ bản cũ' if cur else 'lỗi — chờ thử lại'
        return
    st['state'] = 'đang dựng'
    write_status_soon()
    try:
        tag = build(app, sha)
    except Exception as e:
        st.update(failed=desired, failed_at=time.time(), state='dựng ảnh lỗi', note=tail(f'{LOGS}/build-{aid}.log', 25))
        return
    new = 'b' if cur == 'a' else 'a'
    start(app, new, tag)
    if not wait_healthy(app, new):
        private_fail_log(app, new)
        sh(['docker', 'rm', '-f', f'smai-{aid}-{new}'], check=False)
        st.update(failed=desired, failed_at=time.time(), state='bản mới không khỏe — giữ bản cũ' if cur else 'không khởi động được',
                  note='Ô mới không qua kiểm sức khỏe trong 150 giây (nhật ký chỉ lưu trên máy).')
        return
    st.update(slot=new, desired=desired, sha=sha[:12], tag=tag, deployed_at=time.strftime('%Y-%m-%d %H:%M'), state='đang chạy',
              healthy=True, note='', failed=None)
    write_caddy()
    if cur:
        time.sleep(15)  # để Caddy chuyển hết sang ô mới rồi mới tắt ô cũ
        sh(['docker', 'rm', '-f', f'smai-{aid}-{cur}'], check=False)
    log(aid, 'đã triển khai', sha[:12], 'ở ô', new)


def tail(p, n):
    try:
        lines = open(p, errors='replace').read().splitlines()[-n:]
        # che chuỗi dài giống khóa/bí mật cho chắc
        return '\n'.join(re.sub(r'[A-Za-z0-9_\-+/=]{32,}', '…', l)[:300] for l in lines)
    except Exception:
        return ''


# ───────────────────────── 4. Caddy + Cloudflare ─────────────────────────
APPS = []
STATES = {}


def write_caddy():
    blocks = []
    for app in APPS:
        st = STATES.get(app['id'], {})
        if not st.get('slot'):
            continue
        hosts = list(app.get('hosts') or []) + ([app['test_host']] if app.get('test_host') else [])
        hosts.append(f"{app['id']}.local")
        addrs = ', '.join(f'http://{h}:{LOCAL_PROXY}' for h in hosts)
        blocks.append(f"""{addrs} {{
	bind 127.0.0.1
	reverse_proxy 127.0.0.1:{slot_port(app, st['slot'])} {{
		header_up X-Forwarded-For {{client_ip}}
		header_up X-Real-IP {{client_ip}}
	}}
}}""")
    txt = """{
	auto_https off
	admin localhost:2019
	servers {
		trusted_proxies static 127.0.0.1/32 ::1/128
		client_ip_headers CF-Connecting-IP X-Forwarded-For
	}
}

:80 {
	root * /srv/status
	header Cache-Control no-store
	file_server
}

""" + '\n\n'.join(blocks) + '\n'
    p = CADDY + '/Caddyfile'
    old = open(p).read() if os.path.exists(p) else ''
    if txt == old and running('smai-caddy'):
        return
    with open(p, 'w') as f:
        f.write(txt)
    if not running('smai-caddy'):
        sh(['docker', 'rm', '-f', 'smai-caddy'], check=False)
        sh(['docker', 'run', '-d', '--name', 'smai-caddy', '--restart', 'unless-stopped', '--network', 'host', '--memory', '160m',
            '--log-opt', 'max-size=10m', '-v', f'{CADDY}:/etc/caddy:ro', '-v', f'{STATUS}:/srv/status:ro', '-v', 'smai-caddy-data:/data',
            'caddy:2'], timeout=300)
    else:
        sh(['docker', 'exec', 'smai-caddy', 'caddy', 'reload', '--config', '/etc/caddy/Caddyfile', '--adapter', 'caddyfile'], check=False)


def quick_tunnels(cfg):
    """Đường hầm thử (trycloudflare.com) — không cần tài khoản; dùng khi chưa có đường hầm có tên."""
    urls = {}
    want = cfg.get('quick_tunnels', True) and not named_ready()
    for app in APPS:
        unit = f"smai-quick@{app['id']}.service"
        st = STATES.get(app['id'], {})
        host = (app.get('hosts') or [app.get('test_host')])[0]
        if want and st.get('slot'):
            envf = f"/etc/smai/quick-{app['id']}.env"
            line = f'HOST={host}\n'
            if not os.path.exists(envf) or open(envf).read() != line:
                with open(envf, 'w') as f:
                    f.write(line)
                sh(['systemctl', 'restart', unit], check=False)
            elif sh(['systemctl', 'is-active', unit], check=False) != 'active':
                sh(['systemctl', 'restart', unit], check=False)
            out = sh(f'journalctl -u {unit} -n 200 --no-pager -o cat', check=False)
            m = re.findall(r'https://[a-z0-9-]+\.trycloudflare\.com', out)
            urls[app['id']] = m[-1] if m else None
        else:
            sh(['systemctl', 'stop', unit], check=False)
    return urls


def named_ready():
    return os.path.exists(CF_DIR + '/cert.pem') and os.path.exists('/etc/smai/tunnel.json')


def named_tunnel(vm):
    """Đường hầm có tên: cần đăng nhập Cloudflare 1 lần (anh bấm link trên trang trạng thái)."""
    info = {'login_url': None, 'tunnel': None, 'routed': [], 'route_errors': {}}
    if not os.path.exists(CF_DIR + '/cert.pem'):
        if os.path.exists('/etc/smai/want-cloudflare-login'):
            if sh(['systemctl', 'is-active', 'smai-cf-login.service'], check=False) not in ('active', 'activating'):
                sh(['systemctl', 'start', 'smai-cf-login.service'], check=False)
            out = sh('journalctl -u smai-cf-login.service -n 80 --no-pager -o cat', check=False)
            m = re.findall(r'https://dash\.cloudflare\.com/argotunnel\S+', out)
            info['login_url'] = m[-1] if m else 'đang lấy link…'
        return info
    t = jload('/etc/smai/tunnel.json')
    name = f'smai-{vm}'
    if not t:
        lst = json.loads(sh(['cloudflared', 'tunnel', 'list', '--output', 'json', '--name', name], check=False) or '[]')
        if not lst:
            sh(['cloudflared', 'tunnel', 'create', name], timeout=60)
            lst = json.loads(sh(['cloudflared', 'tunnel', 'list', '--output', 'json', '--name', name]) or '[]')
        tid = lst[0]['id']
        jsave('/etc/smai/tunnel.json', {'name': name, 'id': tid})
        t = {'name': name, 'id': tid}
    info['tunnel'] = t
    conf = f"tunnel: {t['id']}\ncredentials-file: {CF_DIR}/{t['id']}.json\nprotocol: auto\nno-autoupdate: true\ningress:\n  - service: http://127.0.0.1:{LOCAL_PROXY}\n"
    p = '/etc/smai/cloudflared.yml'
    if not os.path.exists(p) or open(p).read() != conf:
        with open(p, 'w') as f:
            f.write(conf)
        sh(['systemctl', 'restart', 'smai-tunnel.service'], check=False)
    elif sh(['systemctl', 'is-active', 'smai-tunnel.service'], check=False) != 'active':
        sh(['systemctl', 'restart', 'smai-tunnel.service'], check=False)
    routed = jload(STATE + '/routed.json', {})
    for app in APPS:
        hosts = ([app['test_host']] if app.get('test_host') else []) + (list(app.get('hosts') or []) if app.get('live') else [])
        manual = set(app.get('dns_manual') or [])  # tên miền ngoài vùng của cert.pem: trỏ tay trong Cloudflare
        for h in hosts:
            if h in manual:
                info.setdefault('dns_manual', []).append(h)
                continue
            if routed.get(h) == t['id']:
                info['routed'].append(h)
                continue
            try:
                sh(['cloudflared', 'tunnel', 'route', 'dns', '--overwrite-dns', t['id'], h], timeout=60)
                routed[h] = t['id']
                info['routed'].append(h)
                log('đã trỏ', h, '→ đường hầm', t['name'])
            except Exception as e:
                info['route_errors'][h] = str(e).splitlines()[-1][:160]
    jsave(STATE + '/routed.json', routed)
    return info


# ───────────────────────── 5. Việc 1 lần ─────────────────────────
def run_jobs(vm):
    done = set(jload(STATE + '/jobs-done.json', []))
    os.makedirs(STATUS + '/jobs', exist_ok=True)
    for grp in ('all', vm):
        d = f'{ORA}/jobs/{grp}'
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            key = f'{grp}/{f}'
            if not f.endswith('.sh') or key in done:
                continue
            log('chạy việc', key)
            r = subprocess.run(['bash', f'{d}/{f}'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=1800)
            with open(f'{STATUS}/jobs/{grp}-{f}.txt', 'w') as o:
                o.write(f'# {key} — mã thoát {r.returncode} — {time.strftime("%Y-%m-%d %H:%M:%S")}\n')
                o.write((r.stdout or '')[-20000:])
            done.add(key)
            jsave(STATE + '/jobs-done.json', sorted(done))


# ───────────────────────── 6. Trạng thái ─────────────────────────
STATUS_DATA = {}


def write_status_soon():
    try:
        write_status()
    except Exception:
        pass


def write_status():
    os.makedirs(STATUS, exist_ok=True)
    data = dict(STATUS_DATA)
    data['time'] = time.strftime('%Y-%m-%d %H:%M:%S %z')
    data['apps'] = {a['id']: {k: STATES.get(a['id'], {}).get(k) for k in
                              ('state', 'healthy', 'sha', 'sha_target', 'deployed_at', 'slot', 'env_at', 'env_count', 'note')}
                    for a in APPS}
    jsave(STATUS + '/status.json', data)
    rows = ''.join(
        f"<tr><td><b>{a}</b></td><td>{v.get('state') or ''}</td><td>{'✅' if v.get('healthy') else ('❌' if v.get('slot') else '')}</td>"
        f"<td><code>{v.get('sha') or ''}</code></td><td>{v.get('deployed_at') or ''}</td>"
        f"<td>{('<a href=' + data.get('quick', {}).get(a) + '>' + data.get('quick', {}).get(a) + '</a>') if data.get('quick', {}).get(a) else ''}</td>"
        f"<td><pre>{(v.get('note') or '').replace('<', '&lt;')}</pre></td></tr>"
        for a, v in data['apps'].items())
    keys = data.get('keys', {})
    deploy = ''.join(f"<tr><td>{r}</td><td><code>{k}</code></td></tr>" for r, k in keys.get('deploy', {}).items())
    html = f"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width"><title>SMAI {data.get('vm')}</title>
<style>body{{font:14px system-ui;margin:16px;color:#111}}td,th{{border:1px solid #ddd;padding:4px 6px;vertical-align:top}}table{{border-collapse:collapse;margin:8px 0}}code{{word-break:break-all}}pre{{margin:0;white-space:pre-wrap;font-size:12px;max-width:520px}}</style>
<h2>Máy {data.get('vm')} — ShopMartAI (Oracle Cloud)</h2>
<p>Cập nhật: {data['time']} · Hạ tầng: <code>{data.get('infra')}</code> · RAM: {data.get('mem')} · Đĩa: {data.get('disk')}</p>
<h3>App</h3><table><tr><th>App</th><th>Trạng thái</th><th>Khỏe</th><th>Mã</th><th>Triển khai</th><th>Đường thử</th><th>Ghi chú</th></tr>{rows}</table>
<h3>Khóa công khai (không phải bí mật)</h3>
<p>Chuyển kín (X25519): <code id=sealed>{keys.get('sealed')}</code></p>
<table><tr><th>Repo</th><th>Khóa triển khai chỉ-đọc</th></tr>{deploy}</table>
<h3>Cloudflare</h3><pre>{json.dumps(data.get('cloudflare'), ensure_ascii=False, indent=1).replace('<', '&lt;')}</pre>
<p>Dữ liệu máy đọc: <a href=status.json>status.json</a> · Việc 1 lần: <a href=jobs/>jobs/</a></p>"""
    with open(STATUS + '/index.html.tmp', 'w', encoding='utf-8') as f:
        f.write(html)
    os.replace(STATUS + '/index.html.tmp', STATUS + '/index.html')


def sysinfo():
    try:
        m = dict(l.split(':', 1) for l in open('/proc/meminfo'))
        tot = int(m['MemTotal'].split()[0]) // 1024
        av = int(m['MemAvailable'].split()[0]) // 1024
        mem = f'{tot - av}/{tot} MB'
    except Exception:
        mem = '?'
    du = shutil.disk_usage('/')
    return mem, f'{(du.total - du.free) // 2**30}/{du.total // 2**30} GB'


def housekeeping():
    p = STATE + '/housekeeping'
    if time.time() - (os.path.getmtime(p) if os.path.exists(p) else 0) < 86400:
        return
    keep = {STATES.get(a['id'], {}).get('tag') for a in APPS}
    imgs = sh("docker images --filter label=smai.app --format '{{.Repository}}:{{.Tag}}'", check=False).split()
    for img in imgs:
        if img not in keep:
            sh(['docker', 'rmi', img], check=False, timeout=120)
    sh('docker builder prune -f --keep-storage 6gb', check=False, timeout=600)
    open(p, 'w').close()


def main():
    os.makedirs(STATE, exist_ok=True)
    os.makedirs(LOGS, mode=0o700, exist_ok=True)
    os.makedirs(CADDY, exist_ok=True)
    os.makedirs('/etc/smai', exist_ok=True)
    lock = open('/run/smai-agent.lock', 'w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return
    vm = open('/etc/smai/vm').read().strip()
    infra = pull_infra()
    sync_units()
    cfg = jload(ORA + '/apps.json', {})
    org = cfg.get('org', 'shoppingstarvn-cloud')
    vmcfg = cfg.get('vms', {}).get(vm, {})
    APPS[:] = vmcfg.get('apps', [])
    sealed_pub()
    try:  # bàn giao máy cũ → máy mới (oracle/handover/<vm>.json); không có tệp thì bỏ qua
        sys.path.insert(0, ORA + '/bin')
        import handover
        hs = handover.run(f'{ORA}/handover/{vm}.json', vm, STATUS, KEYS, STATE)
        if hs:
            STATUS_DATA['handover'] = hs
            log('bàn giao:', hs)
    except Exception as e:
        STATUS_DATA['handover'] = 'lỗi: ' + str(e)[:200]
        log('bàn giao lỗi:', traceback.format_exc())
    STATUS_DATA.update(vm=vm, infra=infra, keys={'sealed': sealed_pub(), 'deploy': {}})
    repos = sorted({a['repo'] for a in APPS})
    for r in repos:
        STATUS_DATA['keys']['deploy'][r] = deploy_key(r, vm)
    ssh_config(repos)
    taken = os.path.exists(STATE + '/handover-done.json')
    for a in APPS:
        STATES[a['id']] = st = jload(f"{STATE}/{a['id']}.json", {})
        if taken and os.path.exists(env_path(a)) and st.get('env_version') is None:
            st['env_version'] = a.get('env_version', 1)  # biến môi trường đã nhận qua bàn giao
            st['env_at'] = 'bàn giao'
    write_caddy()
    for a in APPS:
        st = STATES[a['id']]
        try:
            deploy_app(a, a.get('org', org), st)  # app ở tài khoản GitHub khác ghi "org" riêng
        except Exception as e:
            st['state'] = 'lỗi quản gia'
            st['note'] = str(e)[:300]
            log(a['id'], 'lỗi:', traceback.format_exc())
        jsave(f"{STATE}/{a['id']}.json", st)
    write_caddy()
    try:
        STATUS_DATA['cloudflare'] = named_tunnel(vm)
    except Exception as e:
        STATUS_DATA['cloudflare'] = {'error': str(e)[:300]}
    try:
        STATUS_DATA['quick'] = quick_tunnels(vmcfg)
    except Exception as e:
        log('đường hầm thử lỗi:', e)
    try:
        run_jobs(vm)
    except Exception as e:
        log('việc 1 lần lỗi:', e)
    STATUS_DATA['mem'], STATUS_DATA['disk'] = sysinfo()
    housekeeping()
    write_status()
    log(f'xong lượt trong {time.time() - T0:.0f}s')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        log('LỖI LỚN:', traceback.format_exc())
        raise
