from dtaostats import output
from dtaostats.actors import Actors

def test_document_schema(fixture):
    data, cs = fixture
    doc = output.build_document(cs, {}, {}, [], 1700000000.0)
    assert doc["spec_version"] == 498 and doc["schema"] == 2 and "block" in doc
    sn = next(v for k, v in doc.items() if k.startswith("sn"))
    for key in ("price", "trading_price", "moving_price", "tao_in", "alpha_in", "alpha_out",
                "root_prop", "burnpct", "chain_buy", "alpha_out_emission"):
        assert key in sn, key

def test_csv_header():
    header = output.to_csv({"time": 0, "block": 0}).splitlines()[0]
    assert header.startswith("sn,price,trading_price,moving_price,tao_in")
