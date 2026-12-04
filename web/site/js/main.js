// The page: loads the data and keeps it fresh, draws it as the site's lines of text or as a table, sorts it in
// place when a header link is clicked, and filters it by what is typed at the last prompt.

import { MORE_TEXT, TABLE_TEXT } from "./columns.js";
import { utcDate } from "./format.js";
import { load } from "./load.js";
import { origin, warnings } from "./status.js";
import {
    captionOf, drawHead, drawRows, filtered, hasMore, helpOf, highlighted, order, searchOf, shownSort, sortOf, summary,
    titleOf,
} from "./table.js";

/** How often the page asks the server for new data. A file that did not change costs one short answer. */
const REFRESH_MS = 60_000;
/** A backend writes its folder once a block: while the files come from the data folder, the page asks once a block. */
const BLOCK_MS = 12_000;

const page = {
    skip: document.getElementById("skip"),
    date: document.getElementById("date"),
    status: document.getElementById("status"),
    // the two views of the rows: the site's lines of text, and the table
    lines: { all: document.getElementById("lines"), head: document.getElementById("linehead"), body: document.getElementById("linebody") },
    table: { all: document.getElementById("subnets"), head: document.querySelector("#subnets thead tr"), body: document.querySelector("#subnets tbody") },
    nomatch: document.getElementById("nomatch"),
    summary: document.getElementById("summary"),
    straight: document.getElementById("straight"),
    more: document.getElementById("more"),
    filter: document.getElementById("filter"),
    tip: document.getElementById("tip"),
};
let state; // what load() gave last
let shown; // what the table shows: `state`, or older data while text on the page is selected
let readAt = 0; // when load() gave `state`, on the clock of performance.now()
let askedAt = 0; // when the server was last asked, on the same clock
let failed = ""; // why the last refresh did not work, if it did not
let busy = false; // true while the server is asked: one refresh at a time, so an old answer never comes last

/** True while newer data than the table shows is held back. */
const waiting = () => Boolean(shown) && shown.data !== state.data;

/** Writes a line that a screen reader reads out at each write: only when its text changes. */
function say(element, text) {
    if (element.textContent !== text) element.textContent = text;
}

/**
 * A way to put the keyboard back on the link of a row that holds it now, once the rows are redrawn. A row is a
 * line of the text view or a row of the table; the header is the one row without an id of a subnet.
 */
function focusedLink() {
    const link = document.activeElement;
    const row = link?.closest("#subnets tr") ?? link?.closest("#lines div") ?? null;
    if (!row || link.tagName !== "A") return undefined;
    const at = [...row.querySelectorAll("a")].indexOf(link);
    const again = () => (/^sn/.test(row.id) ? document.getElementById(row.id) : row);
    return () => again()?.querySelectorAll("a")[at]?.focus({ preventScroll: true });
}

/**
 * Draws the page the address names: its file name is the sort, its fragment (#sn72) the picked row, and its
 * query the view: `table` for the table in place of the lines of text, `sim` for the columns a backend adds.
 */
function draw() {
    if (!state) return;
    shown = state;
    const { data } = state;
    const sort = shownSort(sortOf(location.pathname), data);
    document.title = titleOf(sort);
    const rows = order(data, sort);
    const kept = filtered(rows, page.filter.value);
    const refocus = focusedLink();
    const query = new URLSearchParams(location.search);
    const table = query.has("table");
    // The link for the added columns is there only for data that holds them.
    const more = hasMore(data) && query.has("sim");
    page.more.hidden = !hasMore(data);
    page.more.textContent = `[${more ? "x" : " "}] ${MORE_TEXT}`;
    page.more.href = location.pathname + searchOf(!more, table) + location.hash;
    page.straight.textContent = `[${table ? "x" : " "}] ${TABLE_TEXT}`;
    page.straight.href = location.pathname + searchOf(more, !table) + location.hash;
    // one view is drawn, the other is empty and hidden
    const [view, other] = table ? [page.table, page.lines] : [page.lines, page.table];
    other.all.hidden = true;
    other.head.replaceChildren();
    other.body.replaceChildren();
    view.all.hidden = false;
    view.all.setAttribute("aria-label", captionOf(sort, kept.length));
    drawHead(view.head, sort, more, table);
    // the marks are those of the whole page, so a row looks the same with and without a filter
    drawRows(view.body, kept, data, highlighted(rows, sort, data), location.hash.slice(1), more, table);
    refocus?.();
    // a filter that fits no row says so in the table's place
    page.nomatch.hidden = kept.length > 0 || rows.length === 0;
    say(page.nomatch, page.nomatch.hidden ? "" : `no subnet fits "${page.filter.value.trim()}": Esc shows all rows`);
    page.date.textContent = Number.isFinite(data.time) ? utcDate(data.time) : "";
    page.date.title = origin(state);
    page.summary.textContent = summary(data);
    drawStatus();
}

/**
 * Writes the warnings after the date. They are about the data the table shows, and say so when newer data
 * waits. The age of the data is taken from the server's clock, not the viewer's.
 */
function drawStatus() {
    const now = state ? state.now + performance.now() - readAt : Date.now();
    say(page.status, warnings(shown, failed, now, waiting()).map((phrase, i) => (i ? "; " : "  ") + phrase).join(""));
}

/** Asks the server again. New data is drawn; if the server cannot be reached the page keeps what it shows. */
async function refresh() {
    if (busy) return;
    busy = true;
    askedAt = performance.now();
    try {
        const next = await load(state);
        const fresh = next.data !== state?.data;
        state = next;
        readAt = performance.now();
        failed = "";
        if (fresh) console.info(`dtaostats: ${origin(state)}, in ${Math.round(readAt - askedAt)} ms`);
        // a redraw would drop a selection someone is about to copy: the table waits until it is gone
        if (fresh && (!shown || getSelection().isCollapsed)) draw();
        else if (!waiting()) shown = state; // the same table: what the server says of its files may be new
    } catch (error) {
        failed = error.message;
    }
    busy = false;
    drawStatus();
}

/** The time from one round to the next: a block for the files of a data folder, else REFRESH_MS. */
const every = () => (state?.data.source === "folder" ? BLOCK_MS : REFRESH_MS);

/**
 * Refreshes when a round is due: not while the page is hidden, and at once when it is shown again after a while.
 * The timer fires once a block. A round is due from half a block before its time, so that a timer which fires a
 * moment early does not put it off by a whole block.
 */
function tick() {
    if (!document.hidden && performance.now() - askedAt > every() - BLOCK_MS / 2) refresh();
}
setInterval(tick, BLOCK_MS);
document.addEventListener("visibilitychange", tick);
document.addEventListener("selectionchange", () => {
    if (waiting() && getSelection().isCollapsed) draw();
});

// A plain click on a header link sorts in place and puts that page's name in the address, so Back, Forward, a
// reload and a copied link all give the same view. Any other click (new tab, new window) is left to the browser:
// the link is a real one, and the server answers every page name.
const plain = (event) => event.button === 0 && !(event.metaKey || event.ctrlKey || event.shiftKey || event.altKey);
for (const head of [page.lines.head, page.table.head]) {
    head.addEventListener("click", (event) => {
        const link = event.target.closest("a");
        if (!link || !plain(event)) return;
        event.preventDefault();
        link.focus(); // not every browser moves the focus on a click; draw() keeps it on the redrawn link
        history.pushState(null, "", link.pathname + location.search + location.hash);
        draw();
    });
}
// The two links under the rows work the same way: each leads to this page with or without its word in the query.
for (const link of [page.straight, page.more]) {
    link.addEventListener("click", (event) => {
        if (!plain(event)) return;
        event.preventDefault();
        history.pushState(null, "", link.href);
        draw();
    });
}
addEventListener("popstate", draw);
addEventListener("hashchange", draw);

// The header links, some cells and the last prompt explain themselves when the mouse rests on them. A finger and a
// keyboard cannot do that, so a touch, or the keyboard reaching one of them, shows the same words in a line at the
// bottom of the window. A touch elsewhere or Esc takes the line away. With a mouse nothing changes.
function explain(target) {
    const text = (target?.closest?.("#lines [title]") ?? target?.closest?.("#subnets [title]") ?? target?.closest?.("#filter"))?.title ?? "";
    page.tip.textContent = text;
    page.tip.hidden = !text;
}
addEventListener("pointerdown", (event) => {
    if (event.pointerType !== "mouse") explain(event.target);
});
addEventListener("focusin", (event) => {
    if (event.target.matches?.(":focus-visible")) explain(event.target);
});

// The filter: typing anywhere on the page goes to the last prompt, as in a terminal. Esc shows all rows again.
page.filter.addEventListener("input", draw);
addEventListener("keydown", (event) => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key === "Escape") explain(undefined);
    if (event.key === "Escape" && page.filter.value) {
        page.filter.value = "";
        draw();
    } else if (event.key.length === 1 && event.key !== " " && event.target !== page.filter) {
        page.filter.focus({ preventScroll: true }); // the key itself then lands in the prompt
    }
});

// The last prompt also takes a few words as commands, as a shell does: the word, then Enter. `table` and `text`
// are the two views of the rows, `sim` shows or hides the columns a backend adds (only for data that holds them),
// and `help` says all this in the line at the bottom of the window. Anything else stays what it is: a filter.
page.filter.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || !state) return;
    const word = page.filter.value.trim().toLowerCase();
    const query = new URLSearchParams(location.search);
    const [more, table] = [query.has("sim"), query.has("table")];
    const views = new Map([["table", [more, true]], ["text", [more, false]]]);
    if (hasMore(state.data)) views.set("sim", [!more, table]);
    if (!views.has(word) && word !== "help") return;
    event.preventDefault();
    page.filter.value = "";
    const to = views.has(word) ? location.pathname + searchOf(...views.get(word)) + location.hash : "";
    if (to && to !== location.pathname + location.search + location.hash) history.pushState(null, "", to);
    draw();
    page.tip.textContent = word === "help" ? helpOf(hasMore(state.data)) : "";
    page.tip.hidden = word !== "help";
});

// The first link of the page is for the keyboard: it leads past the rows to the last prompt. It moves the keyboard
// and leaves the address, which names the picked row, as it is.
page.skip.addEventListener("click", (event) => {
    if (!plain(event)) return;
    event.preventDefault();
    page.filter.focus();
});

// The disclaimer names the two data files by their full address on this server.
for (const link of document.querySelectorAll("#disclaimer a")) link.textContent = link.href;

await refresh();
document.getElementById(location.hash.slice(1))?.scrollIntoView({ block: "center" });
