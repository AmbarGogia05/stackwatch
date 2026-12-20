#!/usr/bin/env python3
"""Keep identifying network values and credentials out of tracked repo files."""
import ipaddress
import re
import subprocess
from pathlib import Path

root = Path(__file__).resolve().parents[1]
files = subprocess.check_output(['git', 'ls-files', '--cached', '--others', '--exclude-standard', '-z'], cwd=root).split(b'\0')
email = re.compile(r'\b[\w.+-]+@(?:[\w-]+\.)+[a-z]{2,}\b', re.I)
tailnet = re.compile(r'\b(?:[a-z\d-]+\.)+ts\.net\b', re.I)
public_v4 = re.compile(r'(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])')
public_v6 = re.compile(r'(?<![\w:])(?:[a-f\d]{0,4}:){2,7}[a-f\d]{0,4}(?![\w:])', re.I)
private_key = re.compile(r'-{5}BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-{5}', re.I)
openai = re.compile(r'\b([a-z0-9_-]+)\.openai\.azure\.com\b', re.I)
local_or_examples = [ipaddress.ip_network(s) for s in ('0.0.0.0/32', '255.255.255.255/32', '127.0.0.0/8', '10.0.0.0/8', '172.16.0.0/12',
                     '192.168.0.0/16', '169.254.169.254/32', '192.0.2.0/24', '198.51.100.0/24', '203.0.113.0/24', '::/128', '::1/128', 'fc00::/7', 'fe80::/10', '2001:db8::/32')]


def scan(line):
    for addr in email.findall(line):
        if not (addr.lower().endswith(('@example.invalid', '@example.com', '@example.org', '@example.net')) or
                addr in ('sk-ssh-ed25519@openssh.com', 'sk-ecdsa-sha2-nistp256@openssh.com')):
            yield 'non-example e-mail address'
    for domain in tailnet.findall(line):
        if domain.lower().split('.')[-3] != 'your-tailnet':
            yield 'non-example Tailscale DNS name'
    for literal in public_v4.findall(line) + public_v6.findall(line):
        try:
            ip = ipaddress.ip_address(literal)
        except ValueError:
            continue
        if not any(ip in net for net in local_or_examples):
            yield 'IP address outside local/protocol/documentation ranges'
    if private_key.search(line):
        yield 'private key block'
    if any(a.lower() not in ('your_openai_account', 'sample-openai', 'account') for a in openai.findall(line)):
        yield 'non-example Azure OpenAI endpoint'


failures, count = [], 0
for raw in set(files) - {b''}:
    path = root / raw.decode()
    if not path.is_file():
        continue
    count += 1
    for lineno, line in enumerate(path.read_text(errors='replace').splitlines(), 1):
        failures += [f'{path.relative_to(root)}:{lineno}: {reason}' for reason in scan(line)]
if failures:
    raise SystemExit('\n'.join(sorted(failures)))
print(f'Scanned {count} tracked and candidate files: no identifying network values or key blocks')
