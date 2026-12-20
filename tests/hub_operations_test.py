#!/usr/bin/env python3
"""Repeat hub steps against fake commands on PATH and a disposable remote filesystem."""
import base64
import contextlib
import io
import json
import os
import plistlib
import shlex
import subprocess
import sys
import tempfile
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sw = SourceFileLoader('stackwatch_operations', str(ROOT / 'stackwatch')).load_module()
passed = 0


def check(cond, what):
    global passed
    if not cond:
        raise SystemExit('FAIL: ' + what)
    passed += 1
    print('  ok', what)


def key(seed):
    alg = b'ssh-ed25519'
    b = len(alg).to_bytes(4, 'big') + alg + (32).to_bytes(4, 'big') + bytes([seed]) * 32
    return alg.decode() + ' ' + base64.b64encode(b).decode()


FAKE = r'''
import json, os, shlex, shutil, subprocess, sys
from pathlib import Path
root = Path(os.environ['FAKE_ROOT'])
name = Path(sys.argv[0]).name
args = sys.argv[1:]
sub = '00000000-0000-0000-0000-000000000001'
pid = '00000000-0000-0000-0000-000000000002'
marker = os.environ['FAKE_MARKER']
work = root / 'vm'
options = lambda flag: args[args.index(flag) + 1]
with (root / 'calls').open('a') as f:
    f.write(json.dumps([name, *[a for a in args if '\n' not in a and len(a) < 115]]) + '\n')

def remote(code):
    code = code.replace('/etc/', str(work / 'etc') + '/').replace('/usr/local/bin', str(work / 'bin')).replace(
        '/opt/stackwatch', str(work / 'opt')).replace('/usr/sbin/', str(work / 'sbin') + '/').replace('/proc/swaps', str(work / 'swaps'))
    code = code.replace('private(p, 0)', 'private(p, os.getuid())').replace('private(vpn / \'login\', 0)', 'private(vpn / \'login\', os.getuid())').replace(
        'private(state_file, 0)', 'private(state_file, os.getuid())').replace('vpn.stat().st_uid == 0', 'vpn.stat().st_uid == os.getuid()').replace(
        'root.stat().st_uid != 0', 'root.stat().st_uid != os.getuid()')
    prefix = "import os,pwd,types\npwd.getpwnam = lambda n: types.SimpleNamespace(pw_dir=os.environ['HOME'], pw_uid=os.getuid(), pw_gid=os.getgid())\n"
    return subprocess.run([sys.executable, '-'], input=prefix + code, text=True, env=dict(os.environ, HOME=str(work / 'home'))).returncode

if name == 'tailscale':
    if args == ['status', '--json']:
        print(json.dumps({'BackendState': 'Running', 'MagicDNSSuffix': os.environ['FAKE_SUFFIX']}))
    elif args[:3] == ['serve', 'status', '--json']:
        print(json.dumps({'Web': {f"{os.environ['FAKE_FQDN']}:{public}": {'Handlers': {'/': {'Proxy': f'http://127.0.0.1:{local}'}}}
              for public, local in [(443, 8766), (8443, 8765)]}}))
    elif args[0] == 'ssh':
        assert args[1] == 'swadmin@' + os.environ['FAKE_FQDN']
        command = args[2]
        if command in ('sudo -n python3 -', 'python3 -'):
            sys.exit(remote(sys.stdin.read()))
        if command == 'cat ~/.ssh/id_ed25519.pub':
            print(os.environ['FAKE_VM_KEY'])
        elif command == 'cat /etc/ssh/ssh_host_ed25519_key.pub':
            print(os.environ['FAKE_HOST_KEY'])
        else:
            cmd = shlex.split(command)
            assert cmd[:2] == ['python3', '-c']
            sys.exit(subprocess.call([sys.executable, *cmd[1:]], env=dict(os.environ, HOME=str(work / 'home'))))
    else: raise ValueError(args)
elif name == 'az':
    if args[:2] == ['vm', 'show']:
        print(json.dumps(dict(tags=dict(stackwatch=marker), id=f'/subscriptions/{sub}/resourceGroups/test-hub/providers/Microsoft.Compute/virtualMachines/sw-hub',
            networkProfile=dict(networkInterfaces=[dict(id='/fixture/nic')]), identity=dict(principalId=pid))))
    elif args[:3] == ['network', 'nic', 'show']:
        print(json.dumps(dict(networkSecurityGroup=dict(id=f'/subscriptions/{sub}/resourceGroups/test-hub/providers/Microsoft.Network/networkSecurityGroups/nsg'),
                             ipConfigurations=[dict(privateIPAddress='10.0.0.4', publicIPAddress=dict(id='/fixture/pip'))])))
    elif args[:3] == ['network', 'public-ip', 'show']:
        print('203.0.113.20')
    elif args[:4] == ['network', 'nsg', 'rule', 'list']:
        rule = root / 'rule'
        print('[' + rule.read_text() + ']' if rule.is_file() else '[]')
    elif args[:4] in (['network', 'nsg', 'rule', 'create'], ['network', 'nsg', 'rule', 'update']):
        assert (work / 'etc/ssh/sshd_config.d/00-stackwatch.conf').is_file()
        assert '--destination-port-ranges' in args and options('--destination-port-ranges') == '22'
        assert options('--source-address-prefixes') == os.environ.get('FAKE_SOURCE', '198.51.100.7/32')
        (root / 'rule').write_text(json.dumps(dict(name=options('-n'), description=options('--description'),
            access='Allow', direction='Inbound', protocol='Tcp', priority=int(options('--priority')), sourceAddressPrefix=options('--source-address-prefixes'),
            destinationAddressPrefix=options('--destination-address-prefixes'), sourcePortRange='*', destinationPortRange='22')))
    elif args[:3] == ['role', 'assignment', 'list']:
        print('fixture-role-id')
    else: raise ValueError(args)
elif name == 'sshd':
    if args == ['-t']:
        sys.exit(int((root / 'bad-sshd').exists()))
    assert args[:2] == ['-T', '-C']
    print('pubkeyauthentication yes\npasswordauthentication no\nkbdinteractiveauthentication no\npermitrootlogin no\n'
          'authenticationmethods publickey\nallowusers swadmin')
elif name == 'ssh-keygen':
    assert args[0] == '-F' and args[2] == '-f'
    if args[1] == 'gpu.example.invalid':
        print('# Host found: line 1\n|hashed|host ' + os.environ['FAKE_HOST_KEY'])
    if args[1] == 'offline.example.invalid':
        print('offline.example.invalid ' + os.environ['FAKE_HOST_KEY'])
elif name == 'ssh':
    if '-G' in args:
        print('hostname ' + args[-1] + '\nport 22\nuserknownhostsfile ' + str(root / 'laptop/.ssh/known_hosts'))
    elif 'StrictHostKeyChecking=yes' in args:
        assert 'ControlPath=none' in args and 'UpdateHostKeys=no' in args
        box = args[-2]
        assert box != 'unverified.example.invalid'
        cmd = shlex.split(args[-1])
        assert cmd[:2] == ['python3', '-c']
        sys.exit(subprocess.call([sys.executable, *cmd[1:]], env=dict(os.environ, HOME=str(root / box))))
    else:
        assert '-F' in args and 'BatchMode=yes' in args
        sys.exit(int(args[-2].endswith('-offline')))
elif name == 'runuser':
    assert args[:3] == ['-u', 'swadmin', '--']
    sys.exit(subprocess.call(args[3:]))
elif name == 'ip':
    if args[:3] == ['-4', 'route', 'get']:
        print(args[3] + ' dev swvpn0 src 192.0.2.20')
    elif args == ['-4', 'route', 'show', 'default']:
        print('default via 10.0.0.1 dev eth0')
    else: raise ValueError(args)
elif name == 'apt-get':
    if args[:2] == ['install', '-y']:
        assert args[2] == 'openvpn'
        shutil.copy(sys.argv[0], work / 'sbin/openvpn')
    else: assert args == ['update']
elif name == 'openvpn':
    assert args == ['--config', str(work / 'etc/openvpn/stackwatch/profile.ovpn'), '--suppress-timestamps']
    assert (work / 'etc/openvpn/stackwatch/login').is_file()
    case = (root / 'vpn-scenario').read_text()
    if case == 'auth':
        print('AUTH: Received control message: AUTH_FAILED,credentials rejected')
        print('SIGTERM[soft,auth-failure] received, process exiting')
        sys.exit(0)  # OpenVPN can exit successfully on this signal.
    if case == 'token':
        print('Initialization Sequence Completed')
        print('AUTH: Received control message: AUTH_FAILED')
        print('SIGUSR1[soft,auth-failure (auth-token)] received, process restarting')
    if case == 'temporary':
        print('AUTH: Received control message: AUTH_FAILED,TEMP[backoff 30]:try later')
        print('SIGUSR1[soft,auth-temp-failure (server temporary reject)] received, process restarting')
    if case == 'drop':
        print('Initialization Sequence Completed')
        print('SIGUSR1[soft,ping-restart] received, process restarting')
    if case == 'dns':
        print('RESOLVE: Cannot resolve host address: vpn.example.org:1194')
    else:
        print('TLS Error: TLS handshake failed')
        print("PUSH: Received control message: 'note AUTH_FAILED'")
    sys.exit(1)
elif name == 'systemctl':
    if args[0] == '--user':
        status = root / 'linux-active'
        if args[1] in ('is-active', 'is-enabled'): sys.exit(0 if status.is_file() else 1)
        if args[1] in ('enable', 'restart'): status.touch()
        if args[1] == 'disable': status.unlink(missing_ok=True)
    elif args[-1] == 'stackwatch-openvpn.service':
        status = root / 'vpn-active'
        retry = root / 'vpn-retrying'
        login = work / 'etc/openvpn/stackwatch'
        if args[0] == 'is-active': sys.exit(0 if status.is_file() else 1)
        if args[0] == 'show':
            assert args[1:-1] == ['-p', 'ActiveState', '--value']
            print('active' if status.is_file() else 'activating' if retry.is_file() else 'inactive')
        if args[0] == 'enable': (root / 'vpn-enabled').touch()
        if args[0] == 'start':
            unit = (work / 'etc/systemd/system' / args[-1]).read_text()
            if not (login / 'login').is_file():
                assert 'ConditionPathExists=' + str(login / 'login') in unit
                sys.exit(0)
            if (root / 'vpn-scenario').is_file():
                command = shlex.split(next(line.split('=', 1)[1] for line in unit.splitlines() if line.startswith('ExecStart=')))
                # Execute the exact installed helper, with only its root check stubbed.
                code = "import os,runpy,sys; os.geteuid=lambda:0; sys.argv=sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')"
                p = subprocess.run([sys.executable, '-c', code, *command])
                (root / 'vpn-exit').write_text(str(p.returncode))
                retry.unlink(missing_ok=True)
                if 'Restart=always' in unit and f'RestartPreventExitStatus={p.returncode}' not in unit:
                    retry.touch()
            else:
                (login / 'connection-state').write_text('connected\n')
                (login / 'connection-state').chmod(0o600)
                status.touch()
        if args[0] in ('stop', 'disable'):
            status.unlink(missing_ok=True)
            retry.unlink(missing_ok=True)
    else:
        assert args[0] in ('daemon-reload', 'restart', 'start', 'reload', 'is-active')
elif name == 'launchctl':
    status = root / 'mac-active'
    if args[0] == 'print': sys.exit(0 if status.is_file() else 1)
    if args[0] == 'bootstrap': status.touch()
    if args[0] == 'bootout': status.unlink(missing_ok=True)
else: raise ValueError(name)
'''

with tempfile.TemporaryDirectory(prefix='sw-hub-ops-') as tmp:
    d = Path(tmp)
    laptop, vm, bins = d / 'laptop', d / 'vm', d / 'bin'
    for folder in (laptop / '.ssh', vm / 'home/.ssh', vm / 'etc/ssh/sshd_config.d', vm / 'etc/systemd/system',
                   vm / 'etc/stackwatch', vm / 'sbin', vm / 'bin', vm / 'opt', vm / 'home/.local/bin', bins,
                   d / 'gpu.example.invalid', d / 'offline.example.invalid'):
        folder.mkdir(parents=True)
    files = ['az', 'tailscale', 'ssh', 'ssh-keygen', 'systemctl', 'launchctl', 'apt-get', 'runuser', 'ip']
    for name in files + ['sshd']:
        p = (vm / 'sbin' if name == 'sshd' else bins) / name
        p.write_text(f'#!{sys.executable}\n' + FAKE)
        p.chmod(0o700)
    suffix = 'private-fixture.' + 'ts.net'
    ini = d / 'settings.ini'
    ini.write_text(f'''[azure]
location = centralindia
size = Standard_B2als_v2
resource_group = test-hub
[tailscale]
suffix = {suffix}
allowed_logins = owner@example.invalid
[server:good]
host = gpu.example.invalid
user = reader
vpn = true
vpn_address = 192.0.2.10
scheduler = slurm
[server:offline]
host = offline.example.invalid
user = reader
[server:unverified]
host = unverified.example.invalid
user = reader
[public_ssh]
enabled = true
source_cidr = 198.51.100.7/32
public_key = laptop/.ssh/id_ed25519.pub
''')
    s = sw.HubSettings(ini)
    login_dir = vm / 'etc/openvpn/stackwatch'
    (laptop / '.ssh/known_hosts').write_text('existing pins\n')
    (laptop / '.ssh/config').write_text('Host original\n    User preserved\n')
    (laptop / '.ssh/id_ed25519.pub').write_text(key(1))
    (laptop / '.ssh/id_ed25519').touch()
    (vm / 'home/.ssh/id_ed25519').touch(mode=0o600)
    (vm / 'home/.ssh/id_ed25519.pub').write_text(key(2))
    (vm / 'home/.claude.json').write_text('{"oauthAccount":{ "type": "fixture" }}')
    for tool in ('claude', 'codex', 'tmux'):
        (vm / 'home/.local/bin' / tool).touch(mode=0o700)
    (vm / 'swaps').write_text('/swapfile\t file')
    (vm / 'opt/stackwatch').write_text(f'VERSION = "{sw.VERSION}"\n')
    runtime = vm / 'etc/stackwatch/config.ini'
    runtime.write_text(f'[hub]\nenabled = true\npublic_url = {s.dashboard}\ningest_url = {s.ingest}\ncontrol_users = owner@example.invalid\n'
                       '[agent:laptop]\nsecret = placeholder-fixture\n[cluster:legacy]\nhost = local\nenabled = true\n')
    runtime.chmod(0o600)
    env = dict(HOME=str(laptop), XDG_CONFIG_HOME=str(laptop / '.config'), FAKE_ROOT=tmp, FAKE_SUFFIX=suffix,
               FAKE_FQDN=s.fqdn, PATH=str(bins) + os.pathsep + os.environ['PATH'], FAKE_MARKER=s.marker,
               FAKE_VM_KEY=key(2), FAKE_HOST_KEY=key(3))
    calls = lambda: [json.loads(line) for line in (d / 'calls').read_text().splitlines()]
    call_count = lambda *argv: sum(x[:len(argv)] == list(argv) for x in calls())
    profile = d / 'client.ovpn'
    profile.write_text('client\ndev tun\nremote vpn.example.invalid 1194\nroute 203.0.113.1\nredirect-gateway\n'
                       'block-outside-dns\nsetenv opt register-dns\ncomp-lzo no\nns-cert-type server\nauth-user-pass inherited-path\n<ca>\nfixture-cert\n</ca>\n')

    with patch.dict(os.environ, env), patch.object(sw, 'HOME', str(laptop)):
        legacy = sw.Config(str(runtime))
        check(legacy.hub_enabled and legacy.control_users == {'owner@example.invalid'} and legacy.agent_secrets['laptop'] == 'placeholder-fixture'
              and sw.hub_transport(legacy)[0] == 'ssh', 'legacy runtime config and hub SSH transport still load')
        sanitized = sw.validate_vpn_file(s, profile)
        check(sanitized.count('\nroute ') == 1 and '192.0.2.10 255.255.255.255 vpn_gateway' in sanitized
              and all(x not in sanitized for x in ('203.0.113.1', 'block-outside-dns', 'register-dns', 'comp-lzo', 'ns-cert-type', 'inherited-path'))
              and 'allow-compression no' in sanitized and 'auth-retry none' in sanitized,
              'VPN profile keeps only the configured host route and defaults to no compression')
        fixture = ROOT / 'tests/fixtures'
        institute = (fixture / 'institute-openvpn-input.txt').read_text()
        check(sw.vpn_profile(institute, s.servers) == (fixture / 'institute-openvpn-expected.txt').read_text(),
              'institute profile with certificate text and TLS auth comments produces exact OpenVPN config')
        check('remote vpn.example.org\nport 54321\n' in sw.vpn_profile(institute.replace('port 1194', 'port 54321'), s.servers),
              'a nondefault port survives as the default for a portless remote')
        for extra in ('up /some/program\n', 'ca /path\n', '<connection>\nremote x\n</connection>\n', 'dev tap\n',
                      'port 65536\n', 'ecdh-curve foo bar\n', 'compress migrate\n', 'compress lz4-v2\n',
                      'allow-compression maybe\n', 'allow-compression no\ncompress lz4\n'):
            try:
                sw.vpn_profile(profile.read_text() + extra, s.servers)
            except sw.HubError:
                pass
            else:
                raise SystemExit('FAIL unsafe profile option passed')
        check(True, 'VPN refuses scripts, external files, nested options and TAP')
        sw.hub_vpn(s, profile)
        sw.hub_vpn(s, profile)
        unit = (vm / 'etc/systemd/system' / sw.VPN_SERVICE).read_text()
        check((login_dir / 'profile.ovpn').stat().st_mode & 0o777 == 0o600 and login_dir.stat().st_mode & 0o777 == 0o700
              and call_count('apt-get', 'install') == 1 and call_count('systemctl', 'daemon-reload') == 1
              and not (login_dir / 'login').exists(), 'VPN install is idempotent, private and does not request credentials')
        check('StartLimitIntervalSec=0\n' in unit and 'Restart=always\nRestartSec=30s\n' in unit
              and '\nconnect-retry 30 60\nresolv-retry infinite\n' in sanitized and 'connect-retry-max' not in sanitized,
              'VPN retries without a start limit, both within OpenVPN and after process exit')
        ns = {'__name__': 'vpn_login_fixture'}
        helper = (vm / 'bin/stackwatch-vpn-login').read_text()
        exec(compile(helper, 'vpn-login', 'exec'), ns)
        original_umask = os.umask(0o022)
        try:
            with patch('os.geteuid', return_value=0), patch.object(sys.stdin, 'isatty', return_value=True), \
                 patch.object(sys, 'argv', ['stackwatch-vpn-login']), patch('builtins.input', return_value='fixture-user'), \
                 patch('getpass.getpass', return_value='fixture-password'):
                scenario = d / 'vpn-scenario'
                scenario.write_text('dns')
                try:
                    ns['main']()
                except SystemExit as exc:
                    check("Can't reach the VPN gateway" in str(exc) and (login_dir / 'login').is_file()
                          and (d / 'vpn-enabled').is_file() and (d / 'vpn-retrying').is_file(),
                          'DNS failure at first login retains credentials, enables reboot and schedules a retry')
                else:
                    raise SystemExit('FAIL DNS failure reported success')

                def vpn_check():
                    out = io.StringIO()
                    with patch.object(sw, 'check_http', return_value=True), contextlib.redirect_stdout(out):
                        sw.hub_check(s)
                    return next(line for line in out.getvalue().splitlines() if line.startswith('FAIL VPN login and service:'))

                check("can't reach the VPN gateway" in vpn_check(), 'hub check explains the unreachable VPN')
                for transient in ('tls', 'drop', 'token', 'temporary'):
                    scenario.write_text(transient)
                    subprocess.run(['systemctl', 'start', sw.VPN_SERVICE], check=True)
                    check((login_dir / 'login').is_file() and (d / 'vpn-exit').read_text() == '1' and (d / 'vpn-retrying').is_file(),
                          f'VPN keeps login and schedules another attempt after {transient}')

                scenario.write_text('auth')
                subprocess.run(['systemctl', 'start', sw.VPN_SERVICE], check=True)
                check((d / 'vpn-exit').read_text() == '77' and not (d / 'vpn-retrying').exists()
                      and not (login_dir / 'login').exists(), 'a server login rejection clears credentials and prevents restart')
                check('rejected the login (AUTH_FAILED)' in vpn_check(), 'hub check distinguishes a rejected login from a network outage')
                try:
                    ns['main']()
                except SystemExit as exc:
                    check('two minutes' in str(exc) and call_count('openvpn') == 6, 'VPN login helper enforces cooldown without another connection')
                else:
                    raise SystemExit('FAIL no VPN login cooldown')
                (login_dir / 'attempt.lock').write_text('0')
                try:
                    ns['main']()
                except SystemExit as exc:
                    check('rejected the login (AUTH_FAILED)' in str(exc) and call_count('openvpn') == 7
                          and not (login_dir / 'login').exists(), 'interactive rejection reports AUTH_FAILED after one attempt')
                else:
                    raise SystemExit('FAIL rejected login reported success')
                scenario.unlink()
                (login_dir / 'attempt.lock').write_text('0')
                ns['main']()
                check((login_dir / 'login').stat().st_mode & 0o777 == 0o600 and 'fixture-password' not in (d / 'calls').read_text(),
                      'successful VPN launch saves credentials privately without exposing them in argv')
        finally:
            os.umask(original_umask)
        sw.hub_vpn(s, profile)
        check((login_dir / 'login').is_file(), 'reinstalling an unchanged VPN leaves a working login in place')

        check(sw.hub_connect_servers(s) == sw.hub_connect_servers(s) == 1, 'connect-servers reports failed peers on repeat')
        after = sw.Config(str(runtime))
        enabled = {cl.name for cl in after.clusters if cl.enabled}
        authorized = (d / 'gpu.example.invalid/.ssh/authorized_keys').read_text()
        pins = (vm / 'home/.ssh/stackwatch-servers.known_hosts').read_text()
        check(enabled == {'good', 'legacy'} and authorized.count(s.marker) == 1 and s.alias('good') + ' ' + key(3) in pins
              and not (d / 'unverified.example.invalid/.ssh').exists() and call_count('systemctl', 'restart', 'stackwatch') == 1,
              'connect-servers pins a preverified key, preserves owner-managed clusters, and enables only reachable servers')
        sw.hub_claude_md(s)
        rules = vm / 'home/CLAUDE.md'
        check('slurm | VPN' in rules.read_text() and '3 GiB' in rules.read_text() and 'Owner\'s rules' in rules.read_text(),
              'CLAUDE.md uses the server table, machine limits and editable rules')
        rules.write_text('Owner rules kept\n')
        sw.hub_claude_md(s)
        check(rules.read_text() == 'Owner rules kept\n', 'CLAUDE.md is never overwritten')
        start = len(calls())
        with patch('builtins.input', return_value='no'):
            check(sw.hub_public_ssh(s) == 1 and len(calls()) == start, 'public SSH decline touches neither hub nor Azure')
        with patch('builtins.input', return_value='yes'):
            (d / 'bad-sshd').touch()
            try:
                sw.hub_public_ssh(s)
            except sw.HubError as exc:
                check('Azure rule untouched' in str(exc) and not (d / 'rule').exists()
                      and not (vm / 'etc/ssh/sshd_config.d/00-stackwatch.conf').exists(), 'invalid sshd config rolls back before opening the port')
            else:
                raise SystemExit('FAIL insecure sshd passed')
            (d / 'bad-sshd').unlink()
            sw.hub_public_ssh(s)
            sw.hub_public_ssh(s)
        rows = calls()
        check(call_count('az', 'network', 'nsg', 'rule', 'create') == 1 and call_count('az', 'network', 'nsg', 'rule', 'update') == 0
              and next(i for i,r in enumerate(rows) if r[:2] == ['sshd', '-T']) < next(i for i,r in enumerate(rows) if r[:5] == ['az', 'network', 'nsg', 'rule', 'create'])
              and (vm / 'home/.ssh/authorized_keys').read_text().count(s.marker) == 1,
              'sshd effective checks precede scoped rule creation; rerun adds no duplicate key or rule')
        original_ini = ini.read_text()
        for value, cidr in (('198.51.100.0/24', '198.51.100.0/24'), ('any', '0.0.0.0/0'), ('198.51.100.7/32', '198.51.100.7/32')):
            ini.write_text(original_ini.replace('198.51.100.7/32', value))
            settings = sw.HubSettings(ini)
            out = io.StringIO()
            with patch('builtins.input', return_value='yes'), patch.dict(os.environ, {'FAKE_SOURCE': cidr}), contextlib.redirect_stdout(out):
                sw.hub_public_ssh(settings)
            check(settings.cidr == cidr and sw.nsg_rule_matches(json.loads((d / 'rule').read_text()), settings, '10.0.0.4'),
                  f'public SSH sets and recognizes the firewall rule for {value}')
            if value == 'any':
                check(all(x in out.getvalue() for x in ('entire IPv4 internet', 'SSH keys alone', 'passphrase')),
                      'public SSH warns about key-only exposure for any source')

        for platform, service, action in (('darwin', 'launchctl', 'bootstrap'), ('linux', 'systemctl', '--user')):
            before = call_count(service, action)
            with patch.object(sw.sys, 'platform', platform):
                tunnel = sw.HubTunnel(s)
                tunnel.install()
                first = call_count(service, action)
                tunnel.install()
                check(tunnel.pins.read_text() == s.marker + ' ' + key(3) + '\n' and 'StrictHostKeyChecking yes' in tunnel.config.read_text()
                      and tunnel.unit.is_file() and first > before, f'{platform} tunnel pins the trusted OpenSSH host key and installs a unit')
                if platform == 'darwin':
                    args = plistlib.loads(tunnel.unit.read_bytes())['ProgramArguments']
                    check('127.0.0.1:18765:127.0.0.1:8765' in args and call_count(service, action) == first
                          and 'UseKeychain yes' in tunnel.config.read_text(),
                          'launchd rerun leaves one loopback tunnel with Keychain support running')
                else:
                    check(call_count('systemctl', '--user', 'enable') == 1 and call_count('systemctl', '--user', 'restart') == 0
                          and 'UseKeychain' not in tunnel.config.read_text(),
                          'systemd rerun leaves one loopback tunnel running')
                if platform == 'darwin':
                    tunnel.remove()
                    tunnel.remove()
                    check(not tunnel.unit.exists() and 'Host original' in (laptop / '.ssh/config').read_text(),
                          'macOS removal is repeatable and preserves other SSH entries')

        before = len(calls())
        out = io.StringIO()
        with patch.object(sw.sys, 'platform', 'linux'), patch.object(sw, 'check_http', return_value=True), contextlib.redirect_stdout(out):
            rc = sw.hub_check(s)
        output = out.getvalue()
        check(rc == 1 and 'FAIL Server offline:' in output and 'FAIL Server unverified:' in output
              and 'OK   Azure public SSH rule' in output and 'OK   Laptop tunnel' in output and 'OK   VPN kernel routes' in output
              and 'No configuration changed' in output, f'check reports working pieces and fix for each failed server: {output}')
        writes = {'create', 'update', 'restart', 'install', 'bootstrap', 'enable', 'disable'}
        check(not any(writes & set(r[1:5]) for r in calls()[before:]), 'check does not make write calls')
        with patch.object(sw.sys, 'platform', 'linux'):
            sw.HubTunnel(s).remove()
            sw.HubTunnel(s).remove()
        check(not (d / 'linux-active').exists() and (d / 'rule').is_file() and 'Host original' in (laptop / '.ssh/config').read_text(),
              'Linux tunnel removal is repeatable and preserves public rule and other SSH entries')
        before = len(calls())
        with contextlib.redirect_stdout(out):
            sw.hub_destroy(s)
        check(len(calls()) == before and s.marker in out.getvalue() and 'Cost Management Reader' in out.getvalue()
              and 'Nothing was deleted' in out.getvalue(), 'destroy is a local, non-destructive removal checklist')

print(f'all {passed} hub operation checks passed')
