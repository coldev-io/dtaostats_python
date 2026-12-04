// Reads dtaostats.json and dtaostats.csv from the page's own server and joins them into one list of subnets.
// Either file alone draws the page, with blank cells for what it lacks; together they fill each other's gaps.

// The CSV columns the page reads, under the names it uses for them (the JSON's name where the JSON has the
// value). Every other column keeps its own name.
const CSV_NAMES = {
    "sn": "netuid",
    "alpha_in/alpha_held": "alpha_ratio",
    "est_yield_per_4week%": "yield_4wpct",
    "net_yield_per_4week%": "net_yield_per_4week",
    "yield_per_day%": "yield_per_day",
    "yield_per_week%": "yield_per_week",
    "yield_per_4week%": "yield_per_4week",
    "yield_per_year%": "yield_per_year",
    "price_drop_one_day%": "price_drop_one_day",
    "price_drop_one_week%": "price_drop_one_week",
    "price_drop_four_weeks%": "price_drop_four_weeks",
};

// A backend's JSON keeps what today's JSON lacks in groups inside each subnet's entry: `observed` for what it read
// at the block, `sim` for what it simulated, by sell scenario and by horizon in blocks (a day, a week, four
// weeks). The page knows these numbers under the names on the left, the CSV's where the CSV has the number. The
// scenarios are the ones today's columns stand for: the price drops and the 4-week net yield count root's selling.
// The simulated yields in α are in no file of today; the page shows them on request (MORE in columns.js).
export const GROUPED = {
    moving_price: "observed.moving_price",
    registered_at: "observed.registered_at",
    alpha_protocol: "observed.alpha_protocol",
    eq_price: "observed.eq_price",
    yield_per_day: "observed.yield_per_day",
    yield_per_week: "observed.yield_per_week",
    yield_per_4week: "observed.yield_per_4week",
    yield_per_year: "observed.yield_per_year",
    price_drop_one_day: "sim.root.7200.price_drop_pct",
    price_drop_one_week: "sim.root.50400.price_drop_pct",
    price_drop_four_weeks: "sim.root.201600.price_drop_pct",
    net_yield_per_4week: "sim.root.201600.net_yield_pct",
    alpha_yield_none_day: "sim.none.7200.alpha_yield_pct",
    alpha_yield_none_week: "sim.none.50400.alpha_yield_pct",
    alpha_yield_none_four_weeks: "sim.none.201600.alpha_yield_pct",
    alpha_yield_root_day: "sim.root.7200.alpha_yield_pct",
    alpha_yield_root_week: "sim.root.50400.alpha_yield_pct",
    alpha_yield_root_four_weeks: "sim.root.201600.alpha_yield_pct",
    alpha_yield_root_miner_day: "sim.root_miner.7200.alpha_yield_pct",
    alpha_yield_root_miner_week: "sim.root_miner.50400.alpha_yield_pct",
    alpha_yield_root_miner_four_weeks: "sim.root_miner.201600.alpha_yield_pct",
};

// The site writes both files in one run, and a reader can catch the JSON of one run with the CSV of the next.
// These numbers are written at full precision in both files, so equal values mean one run.
const SAME_RUN = [
    "price", "low_price", "tao_in", "alpha_in", "alpha_out", "alpha_held", "alpha_burned", "alpha_ratio",
    "tao_locked", "tao_dereg_excess", "liq_price", "root_prop",
];

/**
 * How long the page waits for an answer of its server. Longer than the server waits for a live source before it
 * falls back, and shorter than the time between two refreshes.
 */
export const TIMEOUT_MS = 20_000;

/** CSV text to rows of strings. Quoted fields are read too: today's file has none, a subnet name may need them. */
function csvRows(text) {
    const rows = [[""]];
    let quoted = false;
    for (let i = 0; i < text.length; i++) {
        const c = text[i];
        const row = rows[rows.length - 1];
        if (quoted) {
            if (c === '"' && text[i + 1] === '"') {
                row[row.length - 1] += '"';
                i++;
            } else if (c === '"') quoted = false;
            else row[row.length - 1] += c;
        } else if (c === '"') quoted = true;
        else if (c === ",") row.push("");
        else if (c === "\n") rows.push([""]);
        else if (c !== "\r") row[row.length - 1] += c;
    }
    return rows.filter((row) => row.length > 1 || row[0] !== "");
}

function csvValue(text) {
    if (text.trim() === "") return undefined;
    const number = Number(text);
    return Number.isNaN(number) ? text : number;
}

/**
 * dtaostats.csv to { subnets }: one object per row, with the JSON's field names. A row with fewer fields than the
 * header is the mark of a file caught half-written, and the whole file is refused.
 */
export function readCsv(text) {
    const [header, ...rows] = csvRows(text);
    const names = (header ?? []).map((name) => CSV_NAMES[name] ?? name);
    const short = rows.findIndex((row) => row.length < names.length);
    if (short !== -1) throw new Error(`row ${short + 1} has ${rows[short].length} of ${names.length} fields`);
    const subnets = rows
        .map((row) => Object.fromEntries(row.map((value, i) => [names[i], csvValue(value)])))
        .filter((s) => Number.isInteger(s.netuid));
    if (subnets.length === 0) throw new Error("dtaostats.csv has no subnet rows");
    return { subnets };
}

/** A subnet's entry with each grouped value it holds also under the page's name for it. The groups stay. */
function named(entry) {
    const row = { ...entry };
    for (const [name, path] of Object.entries(GROUPED)) {
        const value = path.split(".").reduce((node, key) => node?.[key], entry);
        if (value !== undefined) row[name] = value;
    }
    return row;
}

/** dtaostats.json to { block, time, ..., subnets }: the "sn<netuid>" entries become the list, in file order. */
export function readJson(text) {
    let doc;
    try {
        doc = JSON.parse(text);
    } catch (error) {
        // Python writes NaN and Infinity, which JSON does not have. Such a value becomes a blank cell.
        const bare = /"(?:[^"\\]|\\.)*"|-?\b(?:NaN|Infinity)\b/g;
        doc = JSON.parse(text.replace(bare, (match) => (match[0] === '"' ? match : "null")));
    }
    const data = {};
    const subnets = [];
    for (const [key, value] of Object.entries(doc ?? {})) {
        const netuid = /^sn(\d+)$/.exec(key)?.[1];
        if (netuid && value && typeof value === "object") subnets.push({ ...named(value), netuid: Number(netuid) });
        else data[key] = value;
    }
    if (subnets.length === 0) throw new Error("dtaostats.json has no sn<netuid> entries");
    return { ...data, subnets }; // the list is the page's own: a key of that name in the file does not replace it
}

function sameRun(json, csv) {
    if (json.subnets.length !== csv.subnets.length) return false;
    const rows = new Map(csv.subnets.map((s) => [s.netuid, s]));
    // Only two numbers can differ. A value that is missing in a file, or that Python wrote as NaN or Infinity
    // (null from the JSON, the text "nan" from the CSV), says nothing about the run.
    const differ = (a, b) => Number.isFinite(a) && Number.isFinite(b) && a !== b;
    return json.subnets.every((s) => {
        const row = rows.get(s.netuid);
        return row && !SAME_RUN.some((name) => differ(s[name], row[name]));
    });
}

/**
 * Joins the parsed files (either may be undefined). The JSON's value wins where both have one. A CSV of another
 * run is left out and named in `left`. Gives { block, time, subnets, inputs, left }.
 */
export function join(json, csv) {
    if (!json && !csv) throw new Error("no data file");
    if (json && csv && !sameRun(json, csv)) return { ...join(json), left: "the csv is of another run" };
    const rows = new Map((csv?.subnets ?? []).map((s) => [s.netuid, s]));
    const subnets = (json ?? csv).subnets.map((s) => ({ ...rows.get(s.netuid), ...s }));
    return { ...json, subnets, inputs: [json && "json", csv && "csv"].filter(Boolean).join(" + "), left: "" };
}

/**
 * One data file from the page's own server; `last` is what the previous call gave for it. A file the server does
 * not have (404) is simply missing. One it refuses or fails on is missing too, and `failed` says why.
 * A request that has no answer after `limit` ms is given up on.
 */
async function get(name, last, fetchFile, limit) {
    const response = await fetchFile(name, {
        cache: "no-store",
        headers: last?.etag ? { "If-None-Match": last.etag } : {},
        signal: AbortSignal.timeout?.(limit), // a browser without it waits as long as it likes, as before
    });
    const answer = {
        seen: Date.parse(response.headers.get("Date")) || Date.now(),
        cache: response.headers.get("X-Cache-Status") ?? "",
    };
    if (response.status === 304) return { ...last, ...answer };
    if (response.status === 404) return answer;
    if (!response.ok) return { ...answer, failed: `${name}: HTTP ${response.status}` };
    return {
        ...answer,
        text: await response.text(),
        etag: response.headers.get("ETag"),
        source: response.headers.get("X-Data-Source") ?? "",
        modified: Date.parse(response.headers.get("Last-Modified")),
    };
}

const unchanged = (file, last) =>
    file.failed === last?.failed && (file.etag ? file.etag === last?.etag : file.text === last?.text);

function parse(file, read, name, problems) {
    if (file.text === undefined) return undefined;
    try {
        return read(file.text);
    } catch (error) {
        problems.push(`${name} unreadable: ${error.message}`);
        return undefined;
    }
}

/** For the failure of a round of requests: one that ran out of time, said in words; any other as it is. */
function timedOut(limit) {
    return (error) => {
        throw error.name === "TimeoutError" ? new Error(`no answer in ${limit / 1000} s`) : error;
    };
}

/** The paths of the bundled sample on the page's own server. */
export const SAMPLE_FILES = ["sample/dtaostats.json", "sample/dtaostats.csv"];

/**
 * The bundled sample in place of a live source that answered with files the page cannot read: the server serves
 * the sample when the source fails to answer, and an answer that is empty or no data file (a page of HTML, say)
 * is a failure too. `problems` says why; the sample's own trouble, if any, is added to it.
 */
async function sampleFor(state, problems, fetchFile, limit) {
    const [json, csv] = await Promise.all(SAMPLE_FILES.map((name) => get(name, undefined, fetchFile, limit))).catch(timedOut(limit));
    const fromJson = parse(json, readJson, SAMPLE_FILES[0], problems);
    const fromCsv = parse(csv, readCsv, SAMPLE_FILES[1], problems);
    if (!fromJson && !fromCsv) throw new Error(problems.join("; "));
    const data = join(fromJson, fromCsv);
    const file = fromJson === undefined ? csv : json;
    data.source = "sample";
    data.time ??= file.modified / 1000;
    return { ...state, data, file, problems: ["the live source sent no file the page can read", ...problems] };
}

/**
 * Loads both files and gives the page's state; `last` is the state of the previous call.
 *   data      the joined subnets (see join), with `source`: where the server took the files from
 *   file      the file the data is built on: the JSON's answer, or the CSV's when there is no usable JSON
 *   now       the server's clock in ms, so that a wrong clock on the viewer's side cannot hide stale data
 *   problems  what the reader should know, in words
 * `data` is the same object as before when the server has nothing new.
 * One usable file is enough: the other one's trouble goes into `problems`.
 * On a first load, a live source with no usable file gives the bundled sample (sampleFor).
 * Throws when the server cannot be reached, does not answer within `limit` ms, or no file is usable; the caller
 * keeps what it shows.
 */
export async function load(last = {}, fetchFile = fetch, limit = TIMEOUT_MS) {
    const [json, csv] = await Promise.all([
        get("dtaostats.json", last.json, fetchFile, limit),
        get("dtaostats.csv", last.csv, fetchFile, limit),
    ]).catch(timedOut(limit));
    const state = { ...last, json, csv, now: Math.max(json.seen, csv.seen), held: false };
    state.file = last.file && last.file === last.csv ? csv : json;
    if (last.data && !last.held && unchanged(json, last.json) && unchanged(csv, last.csv)) return state;

    const problems = [json, csv].flatMap((file) => file.failed ?? []);
    const fromJson = parse(json, readJson, "dtaostats.json", problems);
    // A CSV from another source than the JSON (say the bundled sample next to a live JSON) cannot be of its run.
    const paired = fromJson === undefined || csv.source === json.source;
    const fromCsv = paired ? parse(csv, readCsv, "dtaostats.csv", problems) : undefined;
    if (!paired && csv.text !== undefined) problems.push("the csv is from another source than the json");
    if (!fromJson && !fromCsv) {
        // with a table on the page, the page keeps it, as on any failure; the files of a data folder are the
        // owner's, and stand alone
        if (!last.data && [json, csv].some((file) => file.source === "live")) return sampleFor(state, problems, fetchFile, limit);
        throw new Error(problems.join("; ") || "no data file");
    }
    const data = join(fromJson, fromCsv);
    if (data.left) problems.push(data.left);
    // A refresh that brings trouble the table did not have (a pair caught between two runs of the writer, a
    // half-written file, a file the server fails on): keep the table once and ask again. If the next answer
    // is no better, show what there is and say why.
    if (problems.length && last.data && !last.held && !last.problems.length) return { ...state, held: true };

    const file = fromJson ? json : csv;
    data.source = file.source;
    data.time ??= file.modified / 1000; // the CSV has no time of its own: the file's time stands in
    return { ...state, data, file, problems };
}
