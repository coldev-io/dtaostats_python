// The table, column by column, in the page's order. A new column is one entry here; a new sort link also needs
// its page name in nginx/site.conf.template, which a test compares with this file.
//
// One entry is a header group and the cells of a row under it:
//   head   the header text: plain strings and sort links, left to right
//   cells  text(s, data) of each cell, with a tooltip or a link where the page has one, and the `width` the site
//          gives the cell in characters: a line of text fills an empty cell with as many blanks. A `joined` cell
//          starts with the sign that ties it to the cell before ("=13.1%", "/368.3"); a table sets it against
//          that cell
// A sort link names its two pages (<id>d.html, <id>u.html), dtaostats.io's own tooltip and the value it sorts by.
// Header texts, tooltips and cell formats are today's dtaostats.io page, character for character.

import { fixed, whole } from "./format.js";
import {
    alphaRatio, ageDays, burnedRatio, eqPrice, equilibrium, immunityLeft, liqRatio, lowRatio, marketCap, minerBurn,
    takeoverReady, tradingPrice, unfavorable,
} from "./derive.js";

const UNIT = " mτ/α";

/** The site writes some of its blanks as no-break spaces: those between its header links, and those of the mark. */
export const NBSP = "\u00a0";

/** A cell's text, or blank when one of its numbers is missing. */
const cell = (values, text) => (values.every(Number.isFinite) ? text(...values) : "");

const field = (name) => (s) => s[name];

/** A cell that holds a percentage: `digits` characters for the number, then the sign. */
const percent = (value, digits, more = {}) => ({
    text: (s, data) => cell([value(s, data)], (v) => fixed(v, 1, digits) + "%"),
    width: digits + 1,
    ...more,
});

/**
 * A header link. `down` marks the three columns whose "d" page is descending; `tie` orders equal values (the
 * default keeps the file's order); `rows` limits the page to some subnets; `highlight` marks each row whose
 * value is above every row before it; `name` is what the title of its page calls it, where two links share a text.
 */
const sort = (id, text, title, key, more = {}) => ({ id, text, title, key, ...more });

function marker(s, data) {
    const age = ageDays(s, data);
    if (unfavorable(s)) {
        const left = immunityLeft(s, data);
        const state = left === undefined ? "" : left > 0 ? ` (${fixed(left, 1)} days of immunity left)` : " (not immune)";
        return { text: "💀", title: "UNFAVORABLE DEREG LOGIC - DO NOT TOUCH" + state };
    }
    if (takeoverReady(s, data) === false) {
        return { text: "+" + NBSP, title: `${fixed(age, 1)} days old, not ready for takeover` };
    }
    return { text: NBSP + NBSP, title: "" };
}

function equilibriumText(s) {
    const trade = equilibrium(s);
    return cell([trade?.alpha, trade?.tao, eqPrice(s)], (alpha, tao, price) =>
        `${alpha >= 0 ? "selling" : "buying"} ${fixed(Math.abs(alpha) / 1000, 1)} kα for ${fixed(tao, 1)} τ ` +
        `would lead to equilibrium between price and liquidation price at ${fixed(price * 1000, 2)}${UNIT}`);
}

/**
 * The site writes the blanks between its header links as no-break spaces, all but the one its line starts with.
 * The entries below are written with plain blanks, to be readable; this gives them the site's characters.
 */
const siteBlanks = (columns, lineStart) => columns.map((column, at) => ({
    ...column,
    head: column.head.map((part, i) => (part.id || (lineStart && at + i === 0) ? part : part.replaceAll(" ", NBSP))),
}));

export const COLUMNS = siteBlanks([
    {
        head: [" ", sort("sn", "SN", "subnet number", field("netuid"))],
        cells: [{ text: (s) => whole(s.netuid, 3), width: 3, href: (s) => `#sn${s.netuid}` }],
    },
    {
        head: ["  "],
        cells: [{ text: (s, data) => marker(s, data).text, width: 2, title: (s, data) => marker(s, data).title }],
    },
    {
        head: ["  ", sort("price", "tr.price", "current price: alpha_sqrt", tradingPrice, { highlight: alphaRatio })],
        cells: [{
            text: (s) => cell([tradingPrice(s)], (price) => fixed(price * 1000, 3) + UNIT),
            width: 10,
            title: (s) => cell([marketCap(s)], (cap) => `mcap: ${fixed(cap, 1)}kτ`),
            href: (s) => `https://taostats.io/subnets/${s.netuid}/chart`,
        }],
    },
    {
        head: [
            "    ",
            sort("mprice", "m.price", "moving average price used for dereg order", field("moving_price"), {
                // this page is the deregistration queue: subnets with immunity left are not on it
                rows: (s, data) => !(immunityLeft(s, data) > 0),
            }),
            " ",
        ],
        cells: [{ text: (s) => cell([s.moving_price], (price) => " " + fixed(price * 1000, 3, 6) + UNIT), width: 12 }],
    },
    {
        head: [" dereg"],
        cells: [{ text: (s, data) => (data.dereg_next === s.netuid ? " now  " : ""), width: 6 }],
    },
    {
        head: [
            "  ",
            sort("low_price", "low price",
                "lowest price: τ_locked/(α_in+α_held) - the price when all holders dump their α", field("low_price")),
            " ",
            sort("low_ratio", "low%",
                "lowest price as percentage of current price: τ_locked/(α_in+α_held)/τ_in*α_in - " +
                "the maximum price drop on full dump of α held", lowRatio),
        ],
        cells: [
            { text: (s) => cell([s.low_price], (price) => fixed(price * 1000, 1, 5) + UNIT), width: 10 },
            { text: (s) => cell([lowRatio(s)], (ratio) => "=" + fixed(ratio, 1, 4) + "%"), width: 6, joined: true },
        ],
    },
    {
        head: ["   ", sort("eqprice", "eqpr", "price at equilibrium", eqPrice), "  "],
        cells: [{ text: (s) => cell([eqPrice(s)], (price) => fixed(price * 1000, 4, 9)), width: 9 }],
    },
    {
        head: ["     ", sort("tao_in", "τ in", "τ in the LP", field("tao_in"), { down: true })],
        cells: [{ text: (s) => cell([s.tao_in], (tao) => fixed(tao, 1, 9)), width: 9 }],
    },
    {
        head: ["    ", sort("alpha_in", "kαin", "α in the LP, per 1000", field("alpha_in"))],
        cells: [{ text: (s) => cell([s.alpha_in], (alpha) => fixed(alpha / 1000, 1, 8)), width: 8 }],
    },
    {
        head: [
            "  ",
            sort("alpha_held", "kαheld",
                "α held by holders, per 1000; equal to α_out-α_burned, INCLUDES protocol alpha", field("alpha_held")),
        ],
        cells: [{ text: (s) => cell([s.alpha_held], (alpha) => fixed(alpha / 1000, 1, 8)), width: 8 }],
    },
    {
        head: ["/prot"],
        cells: [{
            text: (s) => cell([s.alpha_protocol], (alpha) => (alpha > 0 ? "/" + fixed(alpha / 1000, 1, 4) : "")),
            width: 5,
            joined: true,
        }],
    },
    {
        head: [
            " ",
            sort("alpha_burned", "kαbrnd",
                "the amount of α burned (SubnetAlphaOut minus sum(holdings))", field("alpha_burned")),
            " ",
            sort("bratio", "burn%", "the amount of α burned as percentage of α out", burnedRatio, { name: "α burn%" }),
        ],
        cells: [{
            text: (s) => cell([s.alpha_burned, burnedRatio(s)], (burned, ratio) =>
                " " + fixed(burned / 1000, 1, 6) + "=" + fixed(ratio, 1, 4) + "%"),
            width: 13,
            title: (s) => cell([s.alpha_out, s.alpha_held, s.alpha_burned], (out, held, burned) =>
                `${fixed(out, 0)} α out - ${fixed(held, 0)} α held = ${fixed(burned, 0)} α burned`),
        }],
    },
    {
        head: [" ", sort("ratio", "αin:αheld", "the ratio between α in and α held", alphaRatio, { down: true })],
        cells: [{
            // a ratio of 0 has no other side to print: 1 / 0 is no number, and the cell stays empty
            text: (s) => cell([alphaRatio(s), 1 / alphaRatio(s)], (ratio, inverse) =>
                " " + (ratio >= 1 ? fixed(ratio, 2) + ":1.00" : "1.00:" + fixed(inverse, 2))),
            width: 10,
        }],
    },
    {
        head: [
            "   ",
            sort("tao_locked", "τlocked",
                "the amount of τ locked in the pool; what remains in the LP if all holders sell their α",
                field("tao_locked")),
        ],
        cells: [{ text: (s) => cell([s.tao_locked], (tao) => fixed(tao, 1, 10)), width: 10 }],
    },
    {
        head: ["    ", sort("dereg_excess", "τde", "dereg excess in τ", field("tao_dereg_excess"))],
        cells: [{ text: (s) => cell([s.tao_dereg_excess], (tao) => fixed(tao, 1, 7)), width: 7 }],
    },
    {
        head: [
            "  ",
            sort("liq_price", "liq price",
                "liquidation price; τ in the pool divided by α held, the price holders get if the subnet would be dissolved",
                field("liq_price")),
            "   ",
            sort("liq_ratio", "ratio", "liquidation price : current price", liqRatio, { down: true }),
        ],
        cells: [{
            text: (s) => cell([s.liq_price, liqRatio(s)], (price, ratio) =>
                " " + fixed(price * 1000, 2, 6) + UNIT + "=" + fixed(ratio, 1, 5) + "%"),
            width: 19,
            title: equilibriumText,
        }],
    },
    {
        head: [" ", sort("root_prop", "prop", "root proportion for this subnet", field("root_prop")), " "],
        cells: [{ text: (s) => cell([s.root_prop], (share) => " " + fixed(share, 3)), width: 6 }],
    },
    {
        head: [
            " ",
            sort("apy", "DPY  WPY   FPY  APY",
                "APY in α (day, week, 4-week, year); ignores α depreciation due to root sell pressure!",
                field("yield_per_year")),
            "   ",
        ],
        cells: [
            {
                text: (s) => cell([s.yield_per_day], (day) => " " + fixed(day, 1) + "%"),
                width: 5,
                title: () => "DPY; daily percentage yield of α",
            },
            // each of the four is the file's own number: 7 x the day value is not always the week value it prints
            percent(field("yield_per_week"), 4, { title: () => "WPY; weekly percentage yield of α" }),
            percent(field("yield_per_4week"), 5, { title: () => "FPY; 4-weekly percentage yield of α" }),
            percent(field("yield_per_year"), 6, { title: () => "APY; annual percentage yield of α" }),
        ],
    },
    {
        head: [
            sort("price_drop", "d/w/4w pricedrop", "simulated price drop due to root selling in 1, 7 and 28 days",
                field("price_drop_one_week")),
            "  ",
        ],
        cells: [
            percent(field("price_drop_one_day"), 5),
            percent(field("price_drop_one_week"), 5),
            percent(field("price_drop_four_weeks"), 5),
        ],
    },
    {
        head: [
            sort("net_yield", "4w yld", "combined result of 4 week yield and price drop, excludes other sell pressure",
                field("net_yield_per_4week")),
            " ",
        ],
        cells: [percent(field("net_yield_per_4week"), 6)],
    },
    {
        head: [" ", sort("miner_burn", "burn%", "miner burn %", minerBurn, { name: "miner burn%", tie: (a, b) => a.netuid - b.netuid }), " "],
        cells: [percent(minerBurn, 6)],
    },
    {
        head: [
            sort("est_yield", "4w est",
                "combined result of 4 week yield, price drop, including miner sell pressure " +
                "(assuming miners sell all their earnings)", field("yield_4wpct")),
            " ",
        ],
        cells: [percent(field("yield_4wpct"), 6)],
    },
], true);

/**
 * The columns the page adds on request, after the last one of today's page: what a backend's JSON holds beyond
 * today's files. That is the simulated yield in α after a day, a week and four weeks, under each sell scenario.
 * dtaostats.io has no such columns, so their header texts and tooltips are this page's own; the tooltips use the
 * site's words for a yield and for who sells. Each header is as wide as the three cells under it.
 */
const simulated = (head, scenario, selling) => ({
    head: [head],
    cells: [["day", "daily"], ["week", "weekly"], ["four_weeks", "4-weekly"]].map(([span, word]) =>
        percent(field(`alpha_yield_${scenario}_${span}`), 5, {
            title: () => `SIMULATED ${word} percentage yield of α, ${selling}`,
        })),
});

export const MORE = siteBlanks([
    simulated("   sim αyld d/w/4w", "none", "without selling"),
    simulated("     +root selling", "root", "with root selling"),
    simulated("    +miner selling", "root_miner", "with root selling and miners selling all their earnings"),
], false);

/** The cells of one row, left to right. */
export const CELLS = COLUMNS.flatMap((column) => column.cells);

/** The cells that MORE adds to a row. */
export const MORE_CELLS = MORE.flatMap((column) => column.cells);

/** What the link under the table, which shows and hides the columns of MORE, says of them. */
export const MORE_TEXT = "SIMULATED α yields per sell scenario";

/** What the link under the rows, which changes between the lines of text and the table, says of the table. */
export const TABLE_TEXT = "straight columns: the same numbers as a table";

/** The sort links by page name. */
export const SORTS = new Map(COLUMNS.flatMap((column) => column.head).filter((part) => part.id).map((link) => [link.id, link]));

/** The page without a sort name shows `4w est`, highest first. */
export const DEFAULT_SORT = { id: "est_yield", page: "u" };

/**
 * `4w est` is a simulated value: a backend's file has none until its first simulation is through. While no row
 * has one, the page without a sort name shows the first of these that some row has a value for: the yield in α,
 * then the price, highest first.
 */
export const FALLBACK_SORTS = [{ id: "apy", page: "u" }, { id: "price", page: "u" }];
