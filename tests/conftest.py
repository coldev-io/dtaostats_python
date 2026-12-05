import json, os, glob
import pytest
from dtaostats.state import ChainState, SubnetState

FIXT = os.path.join(os.path.dirname(__file__), "fixtures")


def _build(state):
    cs = ChainState(block=state["block"], total_issuance=state["total_issuance"],
                    tao_weight=state["tao_weight"], gate_bar=state["gate_bar"],
                    gate_exp=state["gate_exp"], bar_rank=state["bar_rank"],
                    moving_alpha=state["moving_alpha"], root_tao=state["root_tao"])
    for nu, d in state["subnets"].items():
        d = dict(d); d["emission_weights"] = tuple(d["emission_weights"])
        cs.subnets[int(nu)] = SubnetState(**d)
    return cs


@pytest.fixture(params=sorted(glob.glob(os.path.join(FIXT, "block_*.json"))))
def fixture(request):
    data = json.load(open(request.param))
    return data, _build(data["state"])
