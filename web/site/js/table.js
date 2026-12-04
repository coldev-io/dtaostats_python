// The rows: which ones in which order (plain functions), then the DOM for them, as lines of text or as a table.
// Data reaches the page only as text nodes and as attribute values set through DOM properties, never as markup.

import { CELLS, COLUMNS, DEFAULT_SORT, FALLBACK_SORTS, MORE, MORE_CELLS, SORTS } from "./columns.js";
import { totals } from "./derive.js";
import { fixed } from "./format.js";

/** The sort a page name stands for: "priced.html" is { id: "price", page: "d" }. Any other name is the default. */
export function sortOf(path) {
    const match = /([a-z_]+)([du])\.html$/.exec(path);
    return match && SORTS.has(match[1]) ? { id: match[1], page: match[2] } : DEFAULT_SORT;
}

/**
 * The sort a page shows for the sort its name stands for. A named page shows its own. The page without a sort
 * name shows the default while any row has a number for it; else the first of FALLBACK_SORTS that some row has a
 * number for, so that the page does not open in the order of the file; with none of them, the default.
 */
export function shownSort(sort, data) {
    if (sort !== DEFAULT_SORT) return sort;
    const filled = (candidate) => data.subnets.some((s) => Number.isFinite(SORTS.get(candidate.id).key(s, data)));
    return [DEFAULT_SORT, ...FALLBACK_SORTS].find(filled) ?? DEFAULT_SORT;
}

/** True when the page lists the lowest value first. On three columns the "d" page is the descending one. */
const ascending = (sort) => (sort.page === "d") !== Boolean(SORTS.get(sort.id).down);

/** The page name a header link leads to: the sorted column turns around, every other column opens its "d" page. */
export const pageOf = (link, sort) => `${link.id}${link.id === sort.id && sort.page === "d" ? "u" : "d"}.html`;

/**
 * The title of a sort's page, so that tabs, bookmarks and the history tell the sorts apart: the column's own
 * words and what comes first, as in "dtaostats: tr.price, highest first".
 */
export function titleOf(sort) {
    const column = SORTS.get(sort.id);
    return `dtaostats: ${column.name ?? column.text.replace(/ +/g, " ")}, ${ascending(sort) ? "lowest" : "highest"} first`;
}

/**
 * What a screen reader is told the rows are, as the caption of a table: how many subnets, and in which order.
 * It is the title's words: "128 subnets by tr.price, highest first".
 */
export const captionOf = (sort, count) => `${count} subnets by ${titleOf(sort).replace(/^dtaostats: /, "")}`;

/** The subnets of a page in its order. Rows without a value for the sorted column go last, in either direction. */
export function order(data, sort) {
    const column = SORTS.get(sort.id);
    const sign = ascending(sort) ? 1 : -1;
    const tie = column.tie ?? (() => 0); // the sort is stable, so 0 keeps the file's order
    const rows = column.rows ? data.subnets.filter((s) => column.rows(s, data)) : data.subnets;
    return rows
        .map((s) => ({ s, key: column.key(s, data) }))
        .sort((a, b) => {
            const blank = !Number.isFinite(a.key) - !Number.isFinite(b.key);
            if (blank || !Number.isFinite(a.key)) return blank || tie(a.s, b.s);
            return sign * (a.key - b.key) || tie(a.s, b.s);
        })
        .map((row) => row.s);
}

/** The rows a sort marks: each one whose `highlight` value is above that of every row before it. */
export function highlighted(rows, sort, data) {
    const value = SORTS.get(sort.id).highlight;
    const marked = new Set();
    let best = -Infinity;
    for (const s of value ? rows : []) {
        if (value(s, data) > best) {
            best = value(s, data);
            marked.add(s);
        }
    }
    return marked;
}

/**
 * The rows a filter text keeps: those that fit any of its words. A number ("72" or "sn72") fits the subnet with
 * that number; any other word fits the subnets whose name holds it. While no row has a name, such a word can fit
 * nothing and is left out, so that typing a letter does not empty the table. A text without a word that counts
 * keeps every row.
 */
export function filtered(rows, text) {
    const named = rows.some((s) => s.name);
    const number = (word) => /^(?:sn)?(\d+)$/.exec(word)?.[1];
    const words = text.toLowerCase().split(/[\s,]+/).filter((word) => word && (named || number(word)));
    if (words.length === 0) return rows;
    return rows.filter((s) => words.some((word) =>
        number(word) ? s.netuid === Number(number(word)) : String(s.name ?? "").toLowerCase().includes(word),
    ));
}

/**
 * The amounts per block that follow the pool totals, in the site's order: where a backend's JSON holds each, from
 * the top of the file, and the site's words around it. Today's files hold none of them.
 */
export const PER_BLOCK = [
    ["block_emission", (amount) => `emission ${amount}`],
    ["totals.root_sell_tao_per_block", (amount) => `root selling ${amount}`],
];

/**
 * The line under the table. The files give the pool totals; the block number needs the JSON. Data without any
 * pool amount gets no totals: a sum over nothing is not printed as 0. An amount per block is printed when the
 * JSON holds its number.
 */
export function summary(data) {
    const { taoIn, taoLocked } = totals(data.subnets);
    const block = Number.isFinite(data.block) ? `block #${data.block}` : "";
    const share = (100 * taoLocked) / taoIn;
    const pools = taoIn > 0 ? `τ in pools: ${fixed(taoIn, 1)} total, ${fixed(taoLocked, 1)} locked (${fixed(share, 1)}%)` : "";
    const perBlock = PER_BLOCK.flatMap(([path, words]) => {
        const value = path.split(".").reduce((node, key) => node?.[key], data);
        return Number.isFinite(value) ? words(`${fixed(value, 3)} τ/block`) : [];
    });
    return [[block, pools].filter(Boolean).join(": "), ...perBlock].filter(Boolean).join(", ");
}

function element(tag, properties, ...children) {
    const node = Object.assign(document.createElement(tag), properties);
    node.append(...children);
    return node;
}

/** True when the data holds a number for any of the columns the page adds on request. */
export const hasMore = (data) => data.subnets.some((s) => MORE_CELLS.some((cell) => cell.text(s, data) !== ""));

// The page has two views of the same cells. The first is the site's own: the header and every row are lines of
// text, character for character. The other is a table, which sets the same texts in straight columns. A line and
// its parts carry the roles of a table row and its cells, so a screen reader reads either view as a table.

/** What the address carries after the page name: `sim` with the columns of MORE, `table` in the table view. */
export function searchOf(more, table) {
    const words = [more && "sim", table && "table"].filter(Boolean);
    return words.length ? `?${words.join("&")}` : "";
}

/**
 * What `help` at the last prompt prints: all the prompt takes. A word is a command when Enter follows it; `sim`
 * is named only for data that holds the columns it shows.
 */
export function helpOf(more) {
    const words = [
        "numbers or parts of names: only those subnets",
        "Esc: all rows again",
        "table + Enter: straight columns",
        "text + Enter: the lines of text",
        more && "sim + Enter: the simulated yields, on or off",
        "help + Enter: this line",
    ];
    return words.filter(Boolean).join(" | ");
}

/** A line or a part of one, with its role in the table that the lines stand for. */
function part(tag, role, properties, more = {}) {
    const node = element(tag, properties);
    for (const [name, value] of Object.entries({ role, ...more })) node.setAttribute(name, value);
    return node;
}

/**
 * Fills the header row: one cell per column group, each sort link leading to its page. `more` adds the columns of
 * MORE; `table` gives the cells of a table, else the parts of a line of text. The links lead to pages of the same
 * view with the same columns.
 */
export function drawHead(row, sort, more, table) {
    row.replaceChildren(...[...COLUMNS, ...(more ? MORE : [])].map((column) => {
        const group = table
            ? element("th", { colSpan: column.cells.length, className: column.cells[0].joined ? "joined" : "" })
            : part("span", "columnheader", {}, { "aria-colspan": String(column.cells.length) });
        column.head.forEach((piece) => {
            if (!piece.id) group.append(piece);
            else group.append(element("a", { href: pageOf(piece, sort) + searchOf(more, table), title: piece.title }, piece.text));
            if (piece.id === sort.id) group.setAttribute("aria-sort", ascending(sort) ? "ascending" : "descending");
        });
        return group;
    }));
}

/**
 * Fills the body, one row per subnet. `marked` rows are highlighted; the row named `picked` ("sn72") is the picked
 * one. `more` adds the cells of MORE to each row. A line of text keeps an empty cell's place with blanks, as the
 * site does; in a table the cell is empty.
 */
export function drawRows(body, rows, data, marked, picked, more, table) {
    body.replaceChildren(...rows.map((s) => {
        const id = `sn${s.netuid}`;
        const look = { id, className: [marked.has(s) && "highlight", id === picked && "picked"].filter(Boolean).join(" ") };
        const row = table ? element("tr", look) : part("div", "row", look);
        for (const cell of more ? [...CELLS, ...MORE_CELLS] : CELLS) {
            const text = cell.text(s, data);
            const title = cell.title?.(s, data) ?? "";
            const tip = { ...(title && !cell.href && { title }) };
            const box = table ? element("td", { ...tip, ...(cell.joined && { className: "joined" }) }) : part("span", "cell", tip);
            if (cell.href && text) box.append(element("a", { href: cell.href(s, data), ...(title && { title }) }, text));
            else box.append(table ? text : text || " ".repeat(cell.width));
            row.append(box);
        }
        return row;
    }));
}
