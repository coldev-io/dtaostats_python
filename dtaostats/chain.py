"""Read everything the simulation needs from a subtensor node, at one block.

All storage items are listed in ITEMS. Keys are built locally (no metadata
download) and fetched with state_queryStorageAt in a few batched requests, so a
full snapshot costs a handful of HTTP calls.
"""
import logging
import time
from dataclasses import dataclass, field

from .rpc import Rpc
from .scale import Reader, HASH_PREFIX, storage_key, storage_prefix, u16, unhex

log = logging.getLogger(__name__)

U64_MAX = (1 << 64) - 1


# --- value decoders: bytes -> python value ------------------------------------

def _u(n):
    return lambda b: int.from_bytes(b[:n], 'little')


def _fixed(frac, signed=False):
    return lambda b: int.from_bytes(b[:16], 'little', signed=signed) / (1 << frac)


def _bool(b):
    return b[:1] != b'\0'


def _vec_u64(b):
    return Reader(b).vec(lambda r: r.uint(8))


def _gamma(b):
    return Reader(b).vec(lambda r: (r.uint(2), r.uint(8)))


U16, U64, U8 = _u(2), _u(8), _u(1)
U64F64, U96F32, I96F32 = _fixed(64), _fixed(32), _fixed(32, signed=True)


@dataclass(frozen=True)
class Item:
    name: str          # attribute name in the snapshot
    pallet: str
    storage: str
    decode: object
    default: object    # value when the key is absent (ValueQuery default; None for OptionQuery)
    hasher: str = None  # None: StorageValue (global); else hasher of the NetUid key
    static: bool = False  # rarely changes: reused for Chain.refresh blocks


def _sub(name, storage, decode, default, pallet='SubtensorModule', hasher='Identity', static=False):
    return Item(name, pallet, storage, decode, default, hasher, static)


def _static(name, storage, decode, default):
    return _sub(name, storage, decode, default, static=True)


def _any_incentive(b):
    """Incentive: Vec<PerU16> of the last epoch; True if any miner earned incentive."""
    return any(Reader(b).vec(lambda r: r.uint(2)))


def _swap(name, storage, decode, default, pallet='Swap'):
    return Item(name, pallet, storage, decode, default, 'Twox64Concat')


def _glob(name, storage, decode, default, pallet='SubtensorModule'):
    return Item(name, pallet, storage, decode, default)


# Defaults as declared in pallets/subtensor/src/lib.rs and pallets/swap (spec 498).
_OWNER = 11796 * U64_MAX // 65535
_VALIDATOR = (U64_MAX - _OWNER) // 2
DEFAULT_EMISSION_WEIGHTS = [0, 0, _OWNER, _VALIDATOR, U64_MAX - _OWNER - _VALIDATOR]

GLOBAL_ITEMS = [
    _glob('total_issuance', 'TotalIssuance', U64, 0),
    _glob('moving_alpha', 'SubnetMovingAlpha', I96F32, 0.000003),
    _glob('tao_weight', 'TaoWeight', lambda b: U64(b) / U64_MAX, 971_718_665_099_567_868 / U64_MAX),
    _glob('immunity_period', 'NetworkImmunityPeriod', U64, 1_296_000),
    _glob('tao_in_refund_block', 'TaoInRefundDeploymentBlock', U64, 0),
    _glob('gate_bar', 'EmissionGateBar', U64F64, 0.0),
    _glob('gate_rank', 'EmissionBarRank', U16, 32),
    _glob('gate_quantile', 'EmissionBarQuantile', U64F64, 0.61),
    _glob('gate_exponent', 'EmissionGateExponent', U64F64, 3.0),
    _glob('max_epochs_per_block', 'MaxEpochsPerBlock', U8, None),
    _glob('alpha_staked_backfill', 'TotalAlphaStakedMigration', lambda b: True, False),
]

SUBNET_ITEMS = [
    _sub('added', 'NetworksAdded', _bool, False),
    _sub('mechanism', 'SubnetMechanism', U16, 0),
    _sub('tao_in', 'SubnetTAO', U64, 0),
    _sub('alpha_in', 'SubnetAlphaIn', U64, 0),
    _sub('alpha_out', 'SubnetAlphaOut', U64, 0),
    _sub('alpha_protocol', 'SubnetProtocolAlpha', U64, 0),
    _sub('alpha_staked', 'TotalAlphaStaked', U64, 0),
    _sub('moving_price', 'SubnetMovingPrice', I96F32, 0.0),
    _sub('fast_price', 'SubnetFastMovingPrice', U64F64, None),
    _sub('gamma_price', 'SubnetGammaPrice', U64F64, 0.0),
    _static('ema_halving', 'EMAPriceHalvingBlocks', U64, 201_600),
    _static('registered_at', 'NetworkRegisteredAt', U64, 0),
    _static('first_emission', 'FirstEmissionBlockNumber', U64, None),
    _static('subtoken_enabled', 'SubtokenEnabled', _bool, False),
    _static('registration_allowed', 'NetworkRegistrationAllowed', _bool, True),
    _static('emission_enabled', 'SubnetEmissionEnabled', _bool, True),
    _static('tempo', 'Tempo', U16, 360),
    _static('n', 'SubnetworkN', U16, 0),
    _sub('last_epoch', 'LastEpochBlock', U64, 0),
    _static('emission_weights', 'SubnetEmissionWeights', _vec_u64, DEFAULT_EMISSION_WEIGHTS),
    _static('gamma_shares', 'SubnetGammaEmission', _gamma, []),
    _sub('miner_burned', 'MinerBurned', U96F32, 0.0),
    _static('recycle_withheld', 'RecycleOrBurn', lambda b: U8(b) == 1, False),   # enum: 0 Burn, 1 Recycle
    _static('has_incentive', 'Incentive', _any_incentive, False),
    _sub('pending_epoch_at', 'PendingEpochAt', U64, 0),
    _sub('pending_server', 'PendingServerEmission', U64, 0),
    _sub('pending_validator', 'PendingValidatorEmission', U64, 0),
    _sub('pending_root', 'PendingRootAlphaDivs', U64, 0),
    _sub('pending_owner', 'PendingOwnerCut', U64, 0),
    _sub('pending_gamma', 'PendingGammaEmission', U64, 0),
    # Emission terms the runtime recorded for this block (used by `verify`).
    _sub('rec_tao_in', 'SubnetTaoInEmission', U64, 0),
    _sub('rec_alpha_in', 'SubnetAlphaInEmission', U64, 0),
    _sub('rec_alpha_out', 'SubnetAlphaOutEmission', U64, 0),
    _sub('rec_excess', 'SubnetExcessTao', U64, 0),
    _swap('balancer_quote', 'SwapBalancer', lambda b: U64(b) / 10**18, 0.5),
    _swap('fee_rate', 'FeeRate', U16, 33),
    _swap('reservoir_tao', 'BalancerTaoReservoir', U64, 0),
    _swap('reservoir_alpha', 'BalancerAlphaReservoir', U64, 0),
    _swap('alpha_burned', 'AlphaBurned', U64, 0, pallet='AlphaAssets'),
    _swap('alpha_recycled', 'AlphaRecycled', U64, 0, pallet='AlphaAssets'),
]


@dataclass
class Snapshot:
    block: int
    hash: str
    time: float                     # block timestamp (s)
    spec_version: int
    globals: dict
    root_take: float = 0.18         # root-stake-weighted validator take on root (Delegates)
    read_seconds: float = 0.0
    rpc_calls: int = 0
    subnets: dict = field(default_factory=dict)  # netuid -> {name: value}


def snapshot_to_dict(snap: Snapshot) -> dict:
    return {'block': snap.block, 'hash': snap.hash, 'time': snap.time, 'spec_version': snap.spec_version,
            'root_take': snap.root_take, 'globals': snap.globals,
            'subnets': {str(n): v for n, v in snap.subnets.items()}}


def snapshot_from_dict(d: dict) -> Snapshot:
    return Snapshot(block=d['block'], hash=d['hash'], time=d['time'], spec_version=d['spec_version'],
                    root_take=d['root_take'], globals=d['globals'],
                    subnets={int(n): v for n, v in d['subnets'].items()})


class Chain:
    def __init__(self, rpc: Rpc, chunk: int = 1000, refresh: int = 300):
        """refresh: blocks to reuse the subnet list and root validator takes, which
        rarely change; everything else is read at every block."""
        self.rpc, self.chunk, self.refresh = rpc, chunk, refresh
        self._cache = {}   # name -> (block read, value)

    def _cached(self, name, block, read):
        hit = self._cache.get(name)
        if hit is None or not 0 <= block - hit[0] < self.refresh:
            self._cache[name] = (block, read())
        return self._cache[name][1]

    def head(self, finalized: bool = True) -> tuple[int, str]:
        h = self.rpc.call('chain_getFinalizedHead') if finalized else self.rpc.call('chain_getBlockHash')
        return int(self.rpc.call('chain_getHeader', h)['number'], 16), h

    def block_hash(self, block: int) -> str:
        return self.rpc.call('chain_getBlockHash', block)

    def netuids(self, at: str) -> list[int]:
        """Netuids present in NetworksAdded (the runtime's own list of subnets)."""
        prefix = '0x' + storage_prefix('SubtensorModule', 'NetworksAdded').hex()
        keys, start = [], prefix
        while True:
            page = self.rpc.call('state_getKeysPaged', prefix, 1000, start, at)
            keys += page
            if len(page) < 1000:
                break
            start = page[-1]
        return sorted(int.from_bytes(unhex(k)[32:34], 'little') for k in keys)

    def _query(self, keys: list[str], at: str) -> dict:
        """key -> raw bytes (None if absent), in as few HTTP requests as possible."""
        chunks = [keys[i:i + self.chunk] for i in range(0, len(keys), self.chunk)]
        out = {}
        for result in self.rpc.batch([('state_queryStorageAt', [c, at]) for c in chunks]):
            for change_set in result:
                for k, v in change_set['changes']:
                    out[k] = unhex(v) if v is not None else None
        return out

    def _read_items(self, items, netuids, at) -> dict:
        """netuid -> {name: value} for per-subnet items."""
        keys = {storage_key(it.pallet, it.storage, (it.hasher, u16(n))): (it, n) for n in netuids for it in items}
        raw = self._query(list(keys), at)
        out = {}
        for key, (it, n) in keys.items():
            b = raw.get(key)
            out.setdefault(n, {})[it.name] = it.decode(b) if b is not None else it.default
        return out

    def root_take(self, n: int, at: str) -> float:
        """Average validator take (Delegates) of the root validators, weighted by root
        stake: the share of root dividends that is staked to validators, not sold."""
        uid_keys = [storage_key('SubtensorModule', 'Keys', ('Identity', u16(0)), ('Identity', u16(uid)))
                    for uid in range(n)]
        hotkeys = [b for b in self._query(uid_keys, at).values() if b]
        if not hotkeys:
            return 0.18
        stake_keys = [storage_key('SubtensorModule', 'TotalHotkeyAlpha', ('Blake2_128Concat', hk), ('Identity', u16(0)))
                      for hk in hotkeys]
        take_keys = [storage_key('SubtensorModule', 'Delegates', ('Blake2_128Concat', hk)) for hk in hotkeys]
        raw = self._query(stake_keys + take_keys, at)
        stake = [U64(raw[k]) if raw.get(k) else 0 for k in stake_keys]
        take = [U16(raw[k]) / 65535 if raw.get(k) else 11796 / 65535 for k in take_keys]
        total = sum(stake)
        return sum(s * t for s, t in zip(stake, take)) / total if total else 0.18

    def snapshot(self, block: int = None, block_hash: str = None) -> Snapshot:
        t0 = time.monotonic()
        calls0 = self.rpc.calls
        if block_hash is None:
            block_hash = self.block_hash(block) if block is not None else self.head()[1]
        header, version, now = self.rpc.batch([
            ('chain_getHeader', [block_hash]),
            ('state_getRuntimeVersion', [block_hash]),
            ('state_getStorage', ['0x' + storage_prefix('Timestamp', 'Now').hex(), block_hash]),
        ])
        number = int(header['number'], 16)
        netuids = self._cached('netuids', number, lambda: self.netuids(block_hash))

        static = self._cached('static', number, lambda: self._read_items(
            [it for it in SUBNET_ITEMS if it.static], netuids, block_hash))
        keys = {}
        for it in GLOBAL_ITEMS:
            keys[storage_key(it.pallet, it.storage)] = (it, None)
        for netuid in netuids:
            for it in SUBNET_ITEMS:
                if not it.static:
                    keys[storage_key(it.pallet, it.storage, (it.hasher, u16(netuid)))] = (it, netuid)
        gamma_keys = {storage_key('SubtensorModule', 'UnconvertedGammaEmission', ('Identity', u16(n)),
                                  ('Identity', u16(t))): (n, t)
                      for n, v in static.items() for t, _ in v.get('gamma_shares', [])}
        raw = self._query(list(keys) + list(gamma_keys), block_hash)

        snap = Snapshot(block=number, hash=block_hash,
                        time=int.from_bytes(unhex(now), 'little') / 1000 if now else time.time(),
                        spec_version=version['specVersion'], globals={})
        for key, (it, netuid) in keys.items():
            b = raw.get(key)
            value = it.decode(b) if b is not None else it.default
            if netuid is None:
                snap.globals[it.name] = value
            else:
                snap.subnets.setdefault(netuid, {'netuid': netuid})[it.name] = value
        for netuid, values in static.items():
            if netuid in snap.subnets:
                snap.subnets[netuid].update(values)
        for key, (netuid, target) in gamma_keys.items():
            if netuid in snap.subnets and raw.get(key):
                snap.subnets[netuid].setdefault('unconverted_gamma', {})[str(target)] = U64(raw[key])
        snap.root_take = self._cached('root_take', number,
                                      lambda: self.root_take(snap.subnets[0]['n'], block_hash))
        log.debug('snapshot block %d: %d subnets, %d keys, %d rpc calls, %.2fs',
                  snap.block, len(netuids), len(keys), self.rpc.calls - calls0, time.monotonic() - t0)
        snap.read_seconds, snap.rpc_calls = time.monotonic() - t0, self.rpc.calls - calls0
        return snap
