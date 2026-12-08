#!/usr/bin/env python3
import argparse
import json
from pathlib import Path
import threading
from time import monotonic
from urllib.request import Request, build_opener, ProxyHandler

parser = argparse.ArgumentParser()
parser.add_argument('port', type=int)
parser.add_argument('pid', type=int)
parser.add_argument('name')
parser.add_argument('--tokens', type=int, default=128)
parser.add_argument('--workloads', nargs='+', default=['code', 'prose'])
args = parser.parse_args()
directory = Path(__file__).resolve().parent
opener = build_opener(ProxyHandler({}))
vram = Path('/sys/class/drm/card0/device/mem_info_vram_used')
prompts = {
    'code': 'Write a complete, typed Python implementation of an LRU cache with get, put, eviction, a linked list, and a small unittest suite. Output code only.',
    'prose': 'Explain why the sky is blue, why sunsets look red, and why clouds look white. Use familiar examples and at least five paragraphs.',
}
sample_code = '\n'.join(
    f'def station_{i:02d}(value: float) -> float:\n'
    f'    return round(value * {1 + i/100:.2f}, 2)\n'
    for i in range(28)
)
prompts['edit'] = (
    'Rewrite this entire Python module exactly. Change only the rounding precision in '
    'station_19 from 2 to 3. Keep the blank lines and every other function unchanged. '
    'Output the complete module as code only.\n\n' + sample_code
)
prompts['long'] = 'Here are inventory records produced by a simulation.\n' + ''.join(
    f'Item {i:03}: the warehouse recorded {10+i%23} units of category {i%7} and moved {i%11} units to the dispatch shelf.\n'
    for i in range(40)
) + '\nExplain how to design a Python inventory reconciliation program for these records, including data structures, edge cases, and examples.'
prompts['sustained'] = 'Write a long, complete Python module for a typed in-memory library catalogue. Implement books, patrons, loans, search, holds, validation, and a thorough unittest suite. Respond with code only.'

def read_fields(path, keys):
    return {key.rstrip(':'): int(value) for line in Path(path).read_text().splitlines()
            if (parts := line.split()) and (key := parts[0]).rstrip(':') in keys
            for value in parts[1:2]}

def sample():
    proc = f'/proc/{args.pid}'
    return {
        **read_fields(f'{proc}/io', {'read_bytes'}),
        **read_fields(f'{proc}/status', {'VmRSS', 'VmSwap'}),
        **read_fields('/proc/meminfo', {'MemAvailable'}),
        'vram': int(vram.read_text()),
    }

for index, kind in enumerate(args.workloads):
    prompt = f'<|im_start|>user\n{prompts[kind]}<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n'
    request = Request(f'http://127.0.0.1:{args.port}/completion', data=json.dumps({
        'prompt': prompt, 'n_predict': args.tokens, 'temperature': 0, 'stream': True,
        'cache_prompt': False,
    }).encode(), headers={'Content-Type': 'application/json'})
    samples = [sample()]
    stop = threading.Event()

    def monitor():
        while not stop.wait(0.2):
            try:
                samples.append(sample())
            except FileNotFoundError:
                return

    thread = threading.Thread(target=monitor)
    thread.start()
    start = monotonic()
    first = None
    chunks = []
    final = {}
    try:
        with opener.open(request, timeout=180) as response:
            for line in response:
                if not line.startswith(b'data: '):
                    continue
                data = json.loads(line[6:])
                if data.get('content'):
                    first = first or monotonic()
                    chunks.append(data['content'])
                if data.get('stop'):
                    final = data
        samples.append(sample())
    finally:
        stop.set()
        thread.join()
    timing = final['timings']
    row = {
        'name': args.name, 'workload': kind, 'index': index,
        **timing,
        'ttft_s': round(first - start, 3) if first else None,
        'wall_s': round(monotonic() - start, 3),
        'read_mib': round((samples[-1]['read_bytes'] - samples[0]['read_bytes']) / 2**20, 2),
        'peak_swap_mib': round(max(s['VmSwap'] for s in samples) / 1024, 2),
        'peak_rss_mib': round(max(s['VmRSS'] for s in samples) / 1024, 2),
        'peak_vram_mib': round(max(s['vram'] for s in samples) / 2**20, 2),
        'min_mem_available_mib': round(min(s['MemAvailable'] for s in samples) / 1024, 2),
    }
    with (directory / 'results.jsonl').open('a') as log:
        log.write(json.dumps(row) + '\n')
    (directory / f'{args.name}-{index}-{kind}.txt').write_text(''.join(chunks))
    print(json.dumps(row), flush=True)
