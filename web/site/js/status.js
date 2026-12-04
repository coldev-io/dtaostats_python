// What the reader should know about the data on the page: where it is from, and whether it can be trusted as current.

/** Data older than this many seconds is called old. dtaostats.io writes a new file about every two minutes. */
export const STALE_SECONDS = 600;

const SOURCES = { folder: "the data folder", live: "the live source", sample: "the bundled sample" };

function age(seconds) {
    if (seconds < 2 * 3600) return `${Math.floor(seconds / 60)} minutes`;
    if (seconds < 48 * 3600) return `${Math.floor(seconds / 3600)} hours`;
    return `${Math.floor(seconds / 86400)} days`;
}

/**
 * The warnings for the date line, as short phrases. There are none when the page shows fresh data of its source.
 *   state   what the page shows, as load() gave it; undefined before the first answer
 *   failed  the message of the last refresh if it did not work, else ""
 *   now     the server's clock in ms
 *   newer   true while newer data than `state` waits to be drawn, because text on the page is selected
 */
export function warnings(state, failed, now, newer = false) {
    if (!state) return failed ? [`no data: ${failed}`] : [];
    const { data, file, problems } = state;
    const list = failed ? [`refresh failed (${failed})${newer ? "" : ", this is the last data read"}`] : [];
    if (newer) list.push("newer data waits until no text is selected");
    const seconds = now / 1000 - data.time;
    if (data.source === "sample") list.push("bundled sample, not live data");
    else if (!Number.isFinite(data.time)) list.push("the data does not say when it was written");
    else if (seconds > STALE_SECONDS) list.push(`data is ${age(seconds)} old`);
    if (file.cache === "STALE") list.push("the live source cannot be reached, this is its last copy");
    return [...list, ...problems];
}

/** Where the data on the page is from, in one line: the tooltip of the date line. */
export function origin(state) {
    const { data } = state;
    const files = data.inputs.split(" + ").map((kind) => `dtaostats.${kind}`).join(" and ");
    const block = Number.isFinite(data.block) ? `block ${data.block}, ` : "";
    return `${block}${data.subnets.length} subnets, read from ${files} of ${SOURCES[data.source] ?? "this server"}`;
}
