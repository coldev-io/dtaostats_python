// Number and date formats of the page. dtaostats.io prints its numbers with Python's "%" operator, so fixed()
// gives the text Python gives for the same number.

/** Python's "%<width>.<decimals>f" % x. */
export function fixed(x, decimals, width = 0) {
    let text = x.toFixed(decimals);
    // A value exactly halfway between two results: toFixed takes the upper one, Python the even one.
    // Halfway means x * 2 * 10^decimals is an odd whole number, and the division back gives x without rounding.
    const scale = 10 ** decimals;
    const size = Math.abs(x);
    const twice = size * 2 * scale;
    if (twice % 2 === 1 && twice % 5 ** decimals === 0 && twice / (2 * scale) === size) {
        const lower = (twice - 1) / 2;
        const digits = String(lower % 2 === 0 ? lower : lower + 1).padStart(decimals + 1, "0");
        const cut = digits.length - decimals;
        text = (x < 0 ? "-" : "") + digits.slice(0, cut) + (decimals ? "." + digits.slice(cut) : "");
    }
    if (Object.is(x, -0)) text = "-" + text; // Python keeps the sign of a negative zero
    return text.padStart(width);
}

/** Python's "%<width>d" % n. */
export function whole(n, width = 0) {
    return String(n).padStart(width);
}

const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** A time in seconds since 1970 as `date --utc` prints it: "Wed Dec  2 04:47:36 AM UTC 2026". */
export function utcDate(seconds) {
    const t = new Date(seconds * 1000);
    const two = (n) => String(n).padStart(2, "0");
    const hour = t.getUTCHours();
    return `${DAYS[t.getUTCDay()]} ${MONTHS[t.getUTCMonth()]} ${whole(t.getUTCDate(), 2)} ` +
        `${two(hour % 12 || 12)}:${two(t.getUTCMinutes())}:${two(t.getUTCSeconds())} ${hour < 12 ? "AM" : "PM"} ` +
        `UTC ${t.getUTCFullYear()}`;
}
