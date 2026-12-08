#!/usr/bin/env python3
import argparse
import json
from pathlib import Path
import re
import threading
from time import monotonic
from urllib.request import Request, build_opener, ProxyHandler

cli = argparse.ArgumentParser()
cli.add_argument('pid', type=int)
cli.add_argument('name')
cli.add_argument('--prompt', type=int, default=64000)
cli.add_argument('--reply', type=int, default=32)
cli.add_argument('--followup', action='store_true')
cli.add_argument('--append', action='store_true')
args = cli.parse_args()
base = 'http://127.0.0.1:18891'
directory = Path(__file__).resolve().parent
vram = Path('/sys/class/drm/card0/device/mem_info_vram_used')
gtt = Path('/sys/class/drm/card0/device/mem_info_gtt_used')
opener = build_opener(ProxyHandler({}))

def request(path, data=None, timeout=10):
    payload = json.dumps(data).encode() if data is not None else None
    return opener.open(Request(base + path, data=payload,
                               headers={'Content-Type': 'application/json'}), timeout=timeout)

def tokenize(content):
    with request('/tokenize', {'content': content, 'add_special': False, 'parse_special': True}) as rsp:
        return json.load(rsp)['tokens']

def fields(path, *keys):
    data = {}
    for line in path.read_text().splitlines():
        key, _, value = line.partition(':')
        if key in keys:
            data[key] = int(value.split()[0])
    return data

def sample():
    proc = Path('/proc') / str(args.pid)
    return {**fields(proc / 'status', 'VmRSS', 'VmSwap'),
            **fields(proc / 'io', 'read_bytes'),
            **fields(Path('/proc/meminfo'), 'MemAvailable'),
            'vram': int(vram.read_text()), 'gtt': int(gtt.read_text())}

start_text = ('<|im_start|>user\n'
              'This is a fictional equipment inventory. '
              'The recovery phrase for the North Observatory is COBALT HARBOR 4173. '
              'The recovery phrase for the South Observatory is SILVER MEADOW 8256.\n\n')
questions = [
    '\nEnd of inventory. What is the recovery phrase for the North Observatory? '
    'Reply with the phrase only.',
    '\nEnd of inventory. What is the recovery phrase for the South Observatory? '
    'Print it first, then give a detailed outline for implementing this inventory system.',
]
inventory = ''.join(
    f'Record {i:05d}. At station {i % 37:02d}, the technician counted {i % 19 + 11} '
    f'calibration kits. Survey group {i % 13 + 1} reported typical weather and '
    f'marked the work order as {"complete" if i % 7 else "pending"}.\n'
    for i in range(args.prompt // 20 + 100)
)
suffixes = [
    tokenize(question + '<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n')
    for question in questions
]
prefix = tokenize(start_text + inventory)[:args.prompt - len(suffixes[0])]
assert len(prefix) + len(suffixes[0]) == args.prompt, "fixture shorter than requested context"
print(f'{args.name}: submitting {len(prefix) + len(suffixes[0]):,} prompt tokens', flush=True)

def run(prompt, expected, name):
    samples = [sample()]
    stop = threading.Event()

    def monitor():
        while not stop.wait(1):
            try:
                samples.append(sample())
            except FileNotFoundError:
                break

    thread = threading.Thread(target=monitor)
    thread.start()
    start = monotonic()
    first = None
    output = []
    final = {}
    try:
        with request('/completion', {'prompt': prompt, 'n_predict': args.reply,
                                     'temperature': 0, 'cache_prompt': True, 'stream': True},
                     timeout=5400) as rsp:
            for line in rsp:
                if not line.startswith(b'data: '):
                    continue
                row = json.loads(line[6:])
                if row.get('content'):
                    first = first or monotonic()
                    output.append(row['content'])
                if row.get('stop'):
                    final = row
        samples.append(sample())
    finally:
        stop.set()
        thread.join()
    answer = ''.join(output).strip()
    result = {
        'name': name,
        'submitted': len(prompt),
        **final['timings'],
        'ttft_s': round(first - start, 3) if first else None,
        'wall_s': round(monotonic() - start, 3),
        'recall_pass': bool(re.search(expected, answer, flags=re.I)),
        'answer': answer,
        'truncated': final.get('truncated'),
        'read_mib': round((samples[-1]['read_bytes'] - samples[0]['read_bytes']) / 2**20, 2),
        'peak_rss_mib': round(max(s['VmRSS'] for s in samples) / 1024, 2),
        'peak_swap_mib': round(max(s['VmSwap'] for s in samples) / 1024, 2),
        'peak_vram_mib': round(max(s['vram'] for s in samples) / 2**20, 2),
        'peak_gtt_mib': round(max(s['gtt'] for s in samples) / 2**20, 2),
        'min_mem_available_mib': round(min(s['MemAvailable'] for s in samples) / 1024, 2),
    }
    with (directory / 'results.jsonl').open('a') as log:
        log.write(json.dumps(result) + '\n')
    print(json.dumps(result), flush=True)
    return result

cold = run(prefix + suffixes[0], r'COBALT\s+HARBOR\s+4\s*1\s*7\s*3', args.name)
if args.followup:
    if args.append:
        extra = tokenize(cold['answer'] + '<|im_end|>\n<|im_start|>user\n' +
                         questions[1].lstrip() + '<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n')
        followup_prompt = prefix + suffixes[0] + extra
    else:
        followup_prompt = prefix + suffixes[1]
    warm = run(followup_prompt, r'SILVER\s+MEADOW\s+8\s*2\s*5\s*6', args.name + '-followup')
    assert not warm['truncated'] and warm['recall_pass'], warm
assert not cold['truncated'] and cold['recall_pass'], cold
