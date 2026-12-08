/* One display clock for derived instants. Keep calendar dates and evidence text intact. */
const caseClockFormats = new Map();

function caseTime(value, zone = state.openCase?.display_timezone || "UTC") {
  if (value == null || value === "") return "";
  const text = value instanceof Date ? value.toISOString() : String(value);
  const match = /^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})(:\d{2})?(?:[.,](\d+))?\s*(Z|UTC|[+-]\d{2}(?::?\d{2})?)?$/i.exec(text.trim());
  if (!match) return text;
  let offset = match[5] || "Z";
  if (offset.toUpperCase() === "UTC") offset = "Z";
  if (/^[+-]\d{2}$/.test(offset)) offset += ":00";
  const wall = match[1] + "T" + match[2] + (match[3] || ":00");
  // Date rolls impossible days and 24:00 into a different calendar day.
  const calendar = new Date(wall + "Z");
  if (!Number.isFinite(calendar.getTime()) || calendar.toISOString().slice(0, 19) !== wall) return text;
  const instant = new Date(wall + offset);
  if (!Number.isFinite(instant.getTime())) return text;
  const fraction = (match[4] || "").replace(/0+$/, "");
  let clock, suffix;
  if (zone === "UTC") {
    clock = instant.toISOString().slice(0, 19).replace("T", " ");
    suffix = "Z";
  } else {
    if (!caseClockFormats.has(zone)) {
      caseClockFormats.set(zone, new Intl.DateTimeFormat("en-GB", {
        timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
        timeZoneName: "longOffset",
      }));
    }
    const parts = Object.fromEntries(caseClockFormats.get(zone).formatToParts(instant)
      .map(({ type, value }) => [type, value]));
    clock = parts.year.padStart(4, "0") + "-" + parts.month + "-" + parts.day
      + " " + parts.hour + ":" + parts.minute + ":" + parts.second;
    suffix = parts.timeZoneName.replace(/^GMT/, "") || "+00:00";
  }
  return clock + (fraction ? "." + fraction : "") + suffix;
}
