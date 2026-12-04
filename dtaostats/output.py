"""Write dtaostats.json / dtaostats.csv (atomically) and the per-block history."""
import csv
import io
import json
import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)

# CSV columns: today's dtaostats.csv order first, then the new fields.
CSV_COLUMNS = [
    'sn', 'registered_at', 'price', 'low_price', 'low_price/price%', 'eq_price', 'tao_in', 'alpha_in',
    'alpha_out', 'alpha_held', 'alpha_protocol', 'alpha_burned', 'alpha_in/alpha_held', 'alpha_burned%',
    'tao_locked', 'tao_dereg_excess', 'liq_price', 'liq_price/price%', 'root_prop',
    'yield_per_day%', 'yield_per_week%', 'yield_per_4week%', 'yield_per_year%',
    'price_drop_one_day%', 'price_drop_one_week%', 'price_drop_four_weeks%',
    'net_yield_per_4week%', 'miner_burn', 'est_yield_per_4week%',
    'moving_price', 'emission_share', 'tao_emission', 'alpha_emission', 'balancer_weight', 'tempo',
    'price_day', 'price_week', 'price_4week',
]
# Keys of the summary that are not per-subnet.
SUMMARY_KEYS = ('block', 'time', 'spec_version', 'emission', 'root_selling', 'alpha_burn', 'locked_increase',
                'networkImmunityPeriod', 'taoInRefundDeploymentBlock', 'assumptions')


def to_json(result: dict) -> str:
    """Today's layout ({"time", "block", "sn86": {...}, ...}) plus the summary keys."""
    doc = {k: result[k] for k in SUMMARY_KEYS}
    order = sorted(result['subnets'].values(), key=lambda r: (r.get('price') or 0))  # as today: by price
    for rec in order:
        doc[f"sn{rec['sn']}"] = {k: v for k, v in rec.items() if k != 'sn'}
    return json.dumps(doc, separators=(',', ':'), allow_nan=False)


def to_csv(result: dict) -> str:
    rows = sorted(result['subnets'].values(), key=lambda r: (r.get('price') or 0))
    extra = sorted({k for r in rows for k in r} - set(CSV_COLUMNS))
    columns = [c for c in CSV_COLUMNS if any(c in r for r in rows)] + extra
    buf = io.StringIO()
    w = csv.DictWriter(buf, columns, lineterminator='\n')
    w.writeheader()
    for r in rows:
        w.writerow({c: _fmt(r.get(c)) for c in columns})
    return buf.getvalue()


def _fmt(v):
    if v is None:
        return ''
    if isinstance(v, float):
        return repr(v)
    return v


def _atomic_write(path: Path, text: str):
    tmp = path.with_name(f'.{path.name}.tmp')
    tmp.write_text(text)
    os.replace(tmp, path)          # readers see the old file or the new one, never half


def write(result: dict, out_dir: Path, history: int = 0):
    """Write the latest files; with history > 0 also blocks/<block>.json, keeping that many."""
    out_dir.mkdir(parents=True, exist_ok=True)
    text = to_json(result)
    _atomic_write(out_dir / 'dtaostats.json', text)
    _atomic_write(out_dir / 'dtaostats.csv', to_csv(result))
    if history > 0:
        blocks = out_dir / 'blocks'
        blocks.mkdir(exist_ok=True)
        _atomic_write(blocks / f"{result['block']}.json", text)
        old = sorted(blocks.glob('*.json'), key=lambda p: int(p.stem))[:-history]
        for p in old:
            p.unlink(missing_ok=True)
