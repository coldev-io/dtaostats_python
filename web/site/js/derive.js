// Values the page shows that a data file may not carry. Each function gives undefined when an input is missing,
// so its cell stays blank instead of showing a guess. The formulas are the ones dtaostats.io's own files follow
// on every subnet (README, "Data").

const calc = (inputs, formula) => (inputs.every(Number.isFinite) ? formula(...inputs) : undefined);

const BLOCK_SECONDS = 12;
const MINER_SHARE = 0.41; // json burnpct = 0.41 x csv miner_burn / 100
// Today's files do not carry these two chain settings. The site's page pins the first: age plus "immunity left"
// is 60.0 days on every immune row. It only bounds the second: the "+" rows are the ones younger than a year,
// and would also be with a limit some days off (README, "Data").
const IMMUNITY_DAYS = 60;
const TAKEOVER_DAYS = 365;

/** The current price. The CSV has the pool price and the pool weight w2 instead. */
export const tradingPrice = (s) => s.trading_price ?? calc([s.price, s.w2], (price, w2) => (price * (1 - w2)) / w2);

export const lowRatio = (s) => calc([s.low_price, s.price], (low, price) => (100 * low) / price);

export const eqPrice = (s) =>
    s.eq_price ?? calc([s.tao_in, s.alpha_in, s.alpha_held], (tao, alpha, held) => (4 * tao * alpha) / (alpha + held) ** 2);

export const burnedRatio = (s) => calc([s.alpha_burned, s.alpha_out], (burned, out) => (100 * burned) / out);

export const alphaRatio = (s) => s.alpha_ratio ?? calc([s.alpha_in, s.alpha_held], (alpha, held) => alpha / held);

export const liqRatio = (s) => calc([s.liq_price, s.price], (liq, price) => (100 * liq) / price);

export const minerBurn = (s) => s.miner_burn ?? calc([s.burnpct], (share) => (100 * share) / MINER_SHARE);

/** Market value in kτ, the tooltip of the price cell. */
export const marketCap = (s) =>
    calc([tradingPrice(s), s.alpha_in, s.alpha_held], (price, alpha, held) => (price * (alpha + held)) / 1000);

/** Days since the subnet was registered. Needs the block number (JSON) and registered_at (CSV). */
export const ageDays = (s, data) =>
    calc([data.block, s.registered_at], (block, born) => ((block - born) * BLOCK_SECONDS) / 86400);

export const immunityLeft = (s, data) => calc([ageDays(s, data)], (age) => IMMUNITY_DAYS - age);

export const takeoverReady = (s, data) => calc([ageDays(s, data)], (age) => age >= TAKEOVER_DAYS);

/** True on the rows the site marks with a skull: dissolving the subnet pays holders less than tao_in / alpha_held. */
export const unfavorable = (s) =>
    calc([s.liq_price, s.tao_in, s.alpha_held], (liq, tao, held) => liq < (tao / held) * (1 - 1e-6));

/**
 * The trade that would make the pool price equal the liquidation price: alpha > 0 is sold into the pool,
 * alpha < 0 is bought from it, for `tao` on the constant product tao_in x alpha_in.
 */
export const equilibrium = (s) =>
    calc([s.tao_in, s.alpha_in, s.alpha_held], (tao, alpha, held) => {
        const sold = (held - alpha) / 2;
        const product = tao * alpha;
        return { alpha: sold, tao: sold >= 0 ? tao - product / (alpha + sold) : product / (alpha + sold) - tao };
    });

/** The pool totals of the summary line. */
export function totals(subnets) {
    const sum = (name) => subnets.reduce((total, s) => total + (Number.isFinite(s[name]) ? s[name] : 0), 0);
    return { taoIn: sum("tao_in"), taoLocked: sum("tao_locked") };
}
