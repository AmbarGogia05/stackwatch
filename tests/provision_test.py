#!/usr/bin/env python3
"""Verify settings and run the generated bundle with fake Azure and Tailscale."""
import base64
import configparser
import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from importlib.machinery import SourceFileLoader
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SW = ROOT / 'stackwatch'
sw = SourceFileLoader('stackwatch_provision', str(SW)).load_module()
passed = 0


def check(condition, what):
    global passed
    if not condition:
        raise SystemExit('FAIL: ' + what)
    passed += 1
    print('  ok', what)


def cloud_files(text):
    return {name: gzip.decompress(base64.b64decode(blob)).decode()
            for name, blob in re.findall(r'^  - path: (\S+)\n(?:(?!  - path:).*\n)*?    content: (\S+)$', text, re.M)}


FAKE = r'''
import json, os, shlex, subprocess, sys
from pathlib import Path
root = Path(os.environ['FAKE_ROOT'])
cmd = Path(sys.argv[0]).name
args = sys.argv[1:]
with (root / 'calls').open('a') as f:
    f.write(json.dumps([cmd, *args[:3]]) + '\n')
sub = '00000000-0000-0000-0000-000000000001'
pid = '00000000-0000-0000-0000-000000000002'
options = lambda v: args[args.index(v) + 1]
if cmd == 'az':
    if args[:2] == ['account', 'show']:
        print(sub if '-o' in args and options('-o') == 'tsv' else json.dumps(dict(id=sub, name='Fixture')))
    elif args[:2] == ['group', 'create']:
        pass
    elif args[:2] == ['vm', 'list']:
        if (root / 'marker').exists(): print((root / 'marker').read_text())
    elif args[:2] == ['resource', 'list']:
        if (root / 'other-vm').exists(): print('unrelated resource')
    elif args[:2] == ['vm', 'create']:
        assert options('--nsg-rule') == 'NONE' and '--assign-identity' in args
        assert options('--size') == 'Standard_B2als_v2'
        (root / 'marker').write_text(options('--tags').split('=', 1)[1])
    elif args[:2] == ['vm', 'show']:
        print(pid)
    elif args[:3] == ['cognitiveservices', 'account', 'list']:
        assert "sample-openai" in options('--query')
        if not (root / 'missing-account').exists():
            print('/subscriptions/' + sub + '/resourceGroups/ai/providers/Microsoft.CognitiveServices/accounts/sample-openai')
    elif args[:4] == ['cognitiveservices', 'account', 'deployment', 'list']:
        assert options('-g') == 'ai' and options('-n') == 'sample-openai'
        print(json.dumps([dict(name=f'deployment-{i}', properties=dict(model=dict(name=m)))
                          for i, m in enumerate(('gpt-6.2-sol', 'gpt-6.1-terra', 'gpt-6-luna'), 1)
                          if i != 1 or not (root / 'wrong-model').exists()]))
    elif args[:3] == ['role', 'assignment', 'list']:
        if (root / 'roles').exists():
            for role in (root / 'roles').read_text().splitlines():
                if f"'{role}'" in options('--query'): print('exists')
    elif args[:3] == ['role', 'assignment', 'create']:
        role = options('--role')
        if role == 'Cognitive Services OpenAI User':
            assert options('--scope').endswith('/accounts/sample-openai')
        else:
            assert options('--scope') == '/subscriptions/' + sub
        with (root / 'roles').open('a') as f: f.write(role + '\n')
    elif args[:3] == ['vm', 'run-command', 'invoke']:
        assert 'cloud-init status --wait' in options('--scripts')
        if not (root / 'browser-step').exists():
            (root / 'browser-step').touch()
            print('STACKWATCH_TAILSCALE_LOGIN=https://login.example.invalid/fixture')
        else:
            print('STACKWATCH_TAILSCALE_READY=fixture-device')
    else: raise ValueError(args)
elif cmd == 'tailscale':
    if args == ['status', '--json']:
        print(json.dumps(dict(BackendState='Running', MagicDNSSuffix=os.environ['FAKE_SUFFIX'],
            Peer={'p': {'DNSName': 'sw-hub.' + os.environ['FAKE_SUFFIX'] + '.', 'ID': 'wrong-device' if (root / 'collision').exists() else 'fixture-device'}})))
    elif args[0] == 'ssh':
        if args[2] == 'true': sys.exit(0)
        if args[2] == 'python3 -':
            sys.exit(subprocess.run([sys.executable, '-'], input=sys.stdin.read(), text=True,
                     env=dict(os.environ, HOME=str(root / 'hub-home'))).returncode)
        argv = shlex.split(args[2]); assert argv[:2] == ['bash', '-c'] and len(argv) == 3
        # Run the actual generated remote installer against a fake hub tree.
        argv[2] = argv[2].replace('/etc/stackwatch', str(root / 'etc')).replace('/opt/stackwatch', str(root / 'opt'))
        sys.exit(subprocess.call(argv, env=dict(os.environ, HOME=str(root / 'hub-home'))))
    else:
        assert args[:3] in (['serve', '--bg', '--https=443'], ['serve', '--bg', '--https=8443'], ['funnel', '--bg', '--https=443'])
elif cmd == 'sudo':
    # `install` still enforces real permissions under the fixture; skip only chown.
    out = []
    while args:
        a = args.pop(0)
        if a in ('-o', '-g') and out and out[0] == 'install': args.pop(0)
        else: out.append(a)
    sys.exit(subprocess.call(out))
elif cmd == 'systemctl':
    assert args in (['enable', '--now', 'stackwatch'], ['restart', 'stackwatch'])
elif cmd == 'ssh-keygen':
    Path(options('-f') + '.pub').write_text('fixture public key\n')
else:
    raise ValueError(cmd)
'''

with tempfile.TemporaryDirectory(prefix='sw-provision-') as tmp:
    root = Path(tmp)
    home, bindir = root / 'home', root / 'bin'
    for path in (home, bindir, root / 'opt', root / 'hub-home'):
        path.mkdir()
    for name in ('az', 'tailscale', 'sudo', 'systemctl', 'ssh-keygen'):
        p = bindir / name
        p.write_text(f'#!{sys.executable}\n' + FAKE)
        p.chmod(0o700)
    suffix = 'fixture-team.' + 'ts.net'
    env = dict(os.environ, HOME=str(home), PATH=str(bindir) + os.pathsep + os.environ['PATH'], FAKE_ROOT=tmp,
               FAKE_SUFFIX=suffix, XDG_CONFIG_HOME=str(home / '.config'), XDG_CACHE_HOME=str(home / '.cache'),
               STACKWATCH_CONFIG=str(home / 'config.ini'), STACKWATCH_STATE=str(home / 'state'), STACKWATCH_TAILSCALE='tailscale')
    bundle = root / 'bundle'
    settings = root / 'settings.ini'
    base = f'''[azure]
location = centralindia
size = Standard_B2als_v2
resource_group = fixture-group
[tailscale]
suffix = {suffix}
allowed_logins = owner@example.invalid
[agents]
names = laptop
[server:lab]
host = gpu.example.invalid
user = researcher
scheduler = pbs
'''
    codex = '''[codex]
account = sample-openai
endpoint = https://sample-openai.openai.azure.com
''' + '\n'.join(f'{m} = deployment-{i}' for i, m in enumerate(sw.DEPLOYMENTS, 1)) + '\n'
    def run(*args, **kw):
        return subprocess.run(args, env=env, text=True, capture_output=True, timeout=30, **kw)

    def init(text, out=bundle):
        settings.write_text(text)
        return run(sys.executable, str(SW), 'hub', 'init', '--settings', str(settings), '--out', str(out))

    invalid = [
        ((ROOT / 'hub.ini.example').read_text(), 'placeholder'),
        (base.replace('centralindia', ''), 'location'),
        (base.replace('fixture-group', 'YOUR_RESOURCE_GROUP'), 'placeholder'),
        (base.replace(suffix, 'wrong.invalid'), 'MagicDNS'),
        (base.replace('owner@example.invalid', 'owner'), 'allowed_logins'),
        (base.replace('scheduler = pbs', 'scheduler = other'), 'scheduler'),
        (base.replace('user = researcher', 'user = -oProxyCommand'), 'user'),
        (base.replace('user = researcher', 'user = researcher\nvpn = true'), 'vpn_address'),
        (base.replace('user = researcher', 'user = researcher\nport = 65536'), 'port'),
        (base + '\n[public_ssh]\nenabled = true\nsource_cidr = 2001:db8::/32\n', 'source_cidr'),
        (base + '\n[public_ssh]\nenabled = true\nsource_cidr = 198.51.100.7\n', 'source_cidr'),
        (base + '\n[public_ssh]\nenabled = true\nsource_cidr = 198.51.100.7/33\n', 'source_cidr'),
        (base + '\n[codex]\naccount = sample-openai\nendpoint = https://example.invalid\n', 'matching'),
        (base + codex.replace('deployment-2', 'deployment-1'), 'distinct'),
        (base + '\n[extra]\n', 'unknown'),
        (base + '\n[alerts]\nretry = true\n', 'unknown setting'),
    ]
    for ini, message in invalid:
        p = init(ini)
        check(p.returncode == 1 and message in p.stderr and not bundle.exists(), f'invalid settings fail before writing: {message}')
    p = init(base)
    check(p.returncode == 0 and 'Wrote private hub bundle' in p.stdout, 'valid settings generate offline')
    check(not (root / 'calls').exists(), 'init never runs Azure or SSH')
    check({p.name for p in bundle.iterdir()} == {'cloud-init.yaml', 'create-hub.sh', 'hub-config.ini', 'stackwatch', 'agent-laptop.ini'},
          'bundle contains executable, Azure files and requested agent')
    check(bundle.stat().st_mode & 0o777 == 0o700 and (bundle / 'hub-config.ini').stat().st_mode & 0o777 == 0o600,
          'bundle directory and config modes are private')
    cfg = configparser.ConfigParser()
    cfg.read(bundle / 'hub-config.ini')
    check(cfg['hub']['control_users'] == 'owner@example.invalid' and cfg['cluster:lab']['scheduler'] == 'pbs'
          and not cfg['cluster:lab'].getboolean('enabled') and cfg['claude'].getboolean('usage'), 'runtime config enables only the hub')
    previous = (bundle / 'agent-laptop.ini').read_bytes()
    check(init(base).returncode == 0 and (bundle / 'agent-laptop.ini').read_bytes() == previous, 'repeated init preserves agent secrets')
    cloud = (bundle / 'cloud-init.yaml').read_text()
    contents = cloud_files(cloud)
    check(len(cloud.encode()) <= 65536 and not any('codex-' in p or '.codex/config' in p for p in contents)
          and 'codex/install.sh' in contents['/opt/stackwatch/install-tools.sh'], 'no Codex provider config without an account')
    bash_scripts = [bundle / 'create-hub.sh']
    commands = dict(contents, **{'/opt/stackwatch/remote-install.sh': sw.HUB_INSTALL_SH,
                                  '/opt/stackwatch/remote-upgrade.sh': sw.HUB_UPGRADE_SH,
                                  '/opt/stackwatch/bootstrap-agent.sh': sw.BOOTSTRAP_SH})
    for name, script in commands.items():
        if script.startswith(('#!/bin/bash', '#!/usr/bin/env bash', '#!/bin/sh')):
            bash_scripts.append(root / Path(name).name)
            bash_scripts[-1].write_text(script)
    for path in bash_scripts:
        p = run('bash', '-n', str(path))
        check(p.returncode == 0, f'bash -n {path.name}: {p.stderr}')
    if shutil.which('shellcheck'):
        p = run('shellcheck', '-S', 'warning', *map(str, bash_scripts))
        check(p.returncode == 0, f'ShellCheck: {p.stdout}{p.stderr}')
    else:
        print('  SKIP ShellCheck (not installed)')
    if shutil.which('cloud-init'):
        p = run('cloud-init', 'schema', '--config-file', str(bundle / 'cloud-init.yaml'))
        check(p.returncode == 0, f'cloud-init schema: {p.stdout}{p.stderr}')
    else:
        print('  SKIP cloud-init schema (not installed)')

    (root / 'other-vm').touch()
    p = run('bash', str(bundle / 'create-hub.sh'))
    check(p.returncode and 'empty resource group' in p.stderr, 'provision refuses to adopt an unrelated group')
    (root / 'other-vm').unlink()
    p = run('bash', str(bundle / 'create-hub.sh'))
    check(p.returncode == 0 and 'Hub installed' in p.stdout and 'Open this link to join' in p.stdout, f'provisions with fake Azure and trusted Tailscale: {p.stderr}')
    (root / 'collision').touch()
    try:
        p = run('bash', str(bundle / 'create-hub.sh'))
        check(p.returncode and 'belongs to a different device' in p.stderr, 'checks Azure device identity before sending the bundle over Tailscale')
    finally:
        (root / 'collision').unlink()
    runtime = root / 'etc' / 'config.ini'
    runtime.write_text(runtime.read_text() + '\n[cluster:owner-managed]\nhost = local\n')
    p = run('bash', str(bundle / 'create-hub.sh'))
    calls = [json.loads(x) for x in (root / 'calls').read_text().splitlines()]
    check(p.returncode == 0 and sum(c[:3] == ['az', 'vm', 'create'] for c in calls) == 1
          and (root / 'roles').read_text().splitlines() == ['Monitoring Reader', 'Cost Management Reader']
          and sum(c[:3] == ['systemctl', 'restart', 'stackwatch'] for c in calls) == 1
          and '[cluster:owner-managed]' in runtime.read_text(), 'rerun preserves VM, keys, roles and edited runtime config')
    refused = run(sys.executable, str(SW), 'hub', 'setup', '--settings', str(settings), '--out', str(bundle), input='no\n')
    check(refused.returncode == 1 and 'No resources created' in refused.stdout, 'setup requires informed confirmation')
    p = run(sys.executable, str(SW), 'hub', 'setup', '--settings', str(settings), '--out', str(bundle), input='yes\n')
    laptop_cfg = configparser.ConfigParser()
    laptop_cfg.read(home / 'config.ini')
    check(p.returncode == 0 and 'Created ~/CLAUDE.md' in p.stdout and laptop_cfg['hubctl']['transport'] == 'tailscale'
          and laptop_cfg['hubctl']['host'] == f'sw-hub.{suffix}', f'setup finishes the private bundle and records laptop control settings: {p.stderr}')
    p = run(sys.executable, str(SW), 'hub', 'upgrade')
    check(p.returncode == 0 and '[cluster:owner-managed]' in runtime.read_text(), f'upgrade streams the executable and keeps runtime edits: {p.stderr}')
    (root / 'marker').unlink()
    (root / 'roles').unlink()
    (root / 'etc' / 'config.ini').unlink()
    single = base + '\n' + codex.split('gpt-6.2-sol')[0] + 'gpt-6-luna = only-deployment\n'
    p = init(single, root / 'single-model')
    single_assets = cloud_files((root / 'single-model' / 'cloud-init.yaml').read_text())
    check(p.returncode == 0 and 'model = "only-deployment"' in single_assets['/home/swadmin/.codex/config.toml']
          and len(json.loads(single_assets['/opt/stackwatch/codex-model-catalog.json'])['models']) == 1,
          'can configure only the deployments the account has')
    public_bundle = root / 'public'
    p = init(base.replace('allowed_logins', 'public_ingest = true\nallowed_logins') + '\n' + codex, public_bundle)
    assets = cloud_files((public_bundle / 'cloud-init.yaml').read_text())
    check(p.returncode == 0 and 'deployment-1' in assets['/home/swadmin/.codex/config.toml'] and
          {m['slug'] for m in json.loads(assets['/opt/stackwatch/codex-model-catalog.json'])['models']} ==
          {'deployment-1', 'deployment-2', 'deployment-3'}, 'Codex uses configured endpoint and deployment names')
    (root / 'missing-account').touch()
    p = run('bash', str(public_bundle / 'create-hub.sh'))
    check(p.returncode and 'not found in this subscription' in p.stderr and not (root / 'marker').exists(), 'invalid Codex scope stops before creating VM')
    (root / 'missing-account').unlink()
    (root / 'wrong-model').touch()
    p = run('bash', str(public_bundle / 'create-hub.sh'))
    check(p.returncode and 'deployment missing or not backed by' in p.stderr and not (root / 'marker').exists(),
          'refuses an unverified or mismatched deployment before creating the VM')
    (root / 'wrong-model').unlink()
    p = run('bash', str(public_bundle / 'create-hub.sh'))
    check(p.returncode == 0 and 'Cognitive Services OpenAI User' in (root / 'roles').read_text()
          and '["tailscale", "funnel", "--bg", "--https=443"]' in (root / 'calls').read_text(),
          f'assigns only the configured account role and opts in to Funnel for ingest: {p.stderr}')

print(f'all {passed} provisioning checks passed')
