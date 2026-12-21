"""Optional static plots; matplotlib runs only in a separate uv tool environment."""
import argparse
import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt


def save_svg(fig, path):
    fig.savefig(path, metadata={'Date': None})
    path.write_text('\n'.join(line.rstrip() for line in path.read_text().splitlines())+'\n')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source', type=Path, required=True)
    a = p.parse_args()
    plt.rcParams['svg.hashsalt'] = 'issue32'
    plt.rcParams['font.family'] = 'Noto Sans CJK JP'
    with (a.source/'convergence.csv').open() as f:
        rows = [{k: float(v) for k, v in r.items()} for r in csv.DictReader(f)]
    fig, axes = plt.subplots(1, 2, figsize=(10, 3.7), layout='constrained')
    n = [r['n'] for r in rows]
    axes[0].errorbar(n, [r['win_rate_A'] for r in rows],
        yerr=[[r['win_rate_A']-r['ci_low'] for r in rows], [r['ci_high']-r['win_rate_A'] for r in rows]],
        fmt='o-', capsize=5)
    axes[0].set(ylabel='Aの勝数 / 正常完走数（引き分けを含む）', ylim=(0, 1), title='記述的な95% Wilson区間')
    axes[1].errorbar(n, [r['frag_diff_mean'] for r in rows], yerr=[r['frag_diff_sd'] for r in rows], fmt='o-', capsize=5)
    axes[1].set(ylabel='frag差（A − B）', title='平均 ± 標本標準偏差（信頼区間ではない）')
    for axis in axes:
        axis.set(xlabel='開始順に採用した試合数', xticks=n)
        axis.grid(alpha=.25)
    fig.suptitle('標準MAP01: 同一VisualAgent同士、3 seedの反復評価')
    save_svg(fig, a.source/'convergence.svg')
    plt.close(fig)
    samples = [json.loads(line) for line in (a.source/'timeseries.jsonl').read_text().splitlines()]
    start = samples[0]['at']
    fig, axes = plt.subplots(3, 1, figsize=(10, 7), layout='constrained', sharex=True)
    minutes = [(s['at']-start)/60 for s in samples]
    axes[0].plot(minutes, [sum(c['memory_bytes'] for c in s['containers'].values())/1024**2 for s in samples])
    axes[0].set(ylabel='コンテナRAM合計の標本値 (MiB)')
    axes[1].plot(minutes, [s['output_state_bytes']/1024**2 for s in samples])
    axes[1].set(ylabel='区間内の出力 + 状態ファイル (MiB)')
    axes[2].plot(minutes, [s['host_load'][0] for s in samples])
    axes[2].set(ylabel='ホストの1分間平均負荷', xlabel='本試行開始からの経過時間（分）')
    fig.suptitle('バッチ間の空白と条件変更を含む。統計区間で出力サイズの集計対象を切替')
    save_svg(fig, a.source/'resources.svg')
    plt.close(fig)


if __name__ == '__main__':
    main()
