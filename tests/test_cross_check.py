"""tools/cross_check.py, the cross-check run of the forecast's none scenario, here over 1 and 2 blocks from golden
block 2: a file per horizon with every subnet's two cells and the exact inputs each is made from, a final file that
keeps the same cells, and the forecast's cell function put back afterwards."""

import json
from fractions import Fraction

from dtaostats.chain import forecast as chain_forecast
from tools import cross_check
from .fakes import BLOCK

CELL = {"alpha_yield_pct", "price_drop_pct"}


def number(value):
    """An exact input back from its JSON: {"num", "den"} a Fraction, a decimal string an int."""
    if isinstance(value, dict):
        return Fraction(int(value["num"]), int(value["den"]))
    return int(value) if isinstance(value, str) else value


def test_the_cross_check_writes_each_horizon_with_the_exact_inputs_of_its_cells(tmp_path):
    cell = chain_forecast._metrics
    assert cross_check.main(["--out", str(tmp_path), "--horizons", "1,2"]) == 0
    assert chain_forecast._metrics is cell
    assert sorted(path.name for path in tmp_path.iterdir()) == ["none-1.json", "none-2.json", "none-final.json"]
    final = json.loads((tmp_path / "none-final.json").read_text())
    assert (final["sim_block"], final["scenario"]) == (BLOCK, "none")
    assert sorted(final["kept"]["cells"]) == ["1", "2"]
    for horizon in (1, 2):
        doc = json.loads((tmp_path / f"none-{horizon}.json").read_text())
        assert (doc["sim_block"], doc["scenario"], doc["horizon"]) == (BLOCK, "none", horizon)
        cells, inputs = doc["cells"], doc["exact"]
        assert len(cells) == 128
        assert all(set(values) == CELL for values in cells.values())
        assert list(inputs) == list(cells)
        assert final["kept"]["cells"][str(horizon)] == cells
        for netuid, values in cells.items():  # each cell from its own inputs, as the forecast makes it
            given = {key: number(value) for key, value in inputs[netuid].items()}
            held, opening = given["held_alpha_rao"], given["opening_price"]
            assert values["alpha_yield_pct"] == (
                float(100 * Fraction(given["earned_alpha_rao"], held)) if held > 0 else None)
            assert values["price_drop_pct"] == (
                float(100 * (1 - Fraction(given["price"], opening))) if opening > 0 else None)
