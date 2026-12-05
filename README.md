# dtaostats  -  Part 2 (Python backend)

A subtensor-node-driven backend that writes `dtaostats.json` / `dtaostats.csv` for every finalized
block: each subnet's live state plus a no-trading forecast of the chain over 1 day / 1 week / 4 weeks.
It models the **spec-498 runtime**  -  the emission gate, chain buys, eTAO emission weights, gamma and
the root-proportion injection cap  -  which the current dtaostats.io does not.

**Only dependency: numpy.** Everything else (JSON-RPC, SCALE decode, substrate twox/XXH64 hashers,
the fixed-point coinbase math) is stdlib + this package.

## Accuracy (the point of the rebuild)
The current-block figures are not approximated: the coinbase is ported in integer fixed-point and
reproduces what the chain itself recorded, **to 0 rao**, for every emit subnet:

```
python -m dtaostats verify --blocks 20            # against any archive node
# SubnetTaoInEmission / ExcessTao / AlphaOutEmission / MovingPrice: exact 131/131
# SubnetAlphaInEmission: exact ~130/131 (<=1-ULP residual, see SPEC.md)
```

The 1d/1w/4w **forecast** is a float64 projection of the same coinbase with trading excluded; it
tracks the exact engine to ~1e-10 relative (see `docs/ACTORS.md` for the actors model and
trade-offs, and `SPEC.md` for the fixed-point rules and verification).

## Run
```
docker compose up -d                              # one JSON/CSV per block in ./data
# or, against your own node:
DTAOSTATS_RPC_URL=http://your-node:9933 docker compose up -d

python -m dtaostats once --at 9647900 --stdout    # one document for a block
python -m dtaostats serve --out ./data            # follow finalized heads
python -m dtaostats verify --blocks 20            # the model vs the chain
python -m pytest                                  # offline tests (frozen fixtures, no node)
```

Output schema and columns: `SCHEMA.md`. Runtime math and verification: `SPEC.md`.
`DTAOSTATS_RPC_URL` points at the subtensor JSON-RPC endpoint (defaults to a public archive).

## Running next to your archive node
- **Archive node:** the backend talks JSON-RPC over HTTP to the node. `docker compose up -d` assumes
  it at `host.docker.internal:9944` (subtensor serves HTTP and WS on 9944); set `DTAOSTATS_RPC_URL`
  for any other address. No ports are published  -  this backend only writes `dtaostats.json`/`.csv`
  to the `./data` volume (Part 1 serves them).
- **Build-time domains to whitelist:** the image `pip install`s numpy from PyPI, so the build needs
  `pypi.org` and `files.pythonhosted.org`. At runtime it reaches only the archive node (no external
  domains).
