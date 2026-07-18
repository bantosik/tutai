/** Key-title helpers — a Stream Deck key fits ~9 characters per line
 * and three lines of text before it turns to mush. */

/** Flatten whitespace and hard-wrap into at most `lines` lines of
 * `width` chars; the last line gets an ellipsis when truncated. */
export function wrapTitle(text: string, width = 9, lines = 2): string {
	const flat = text.split(/\s+/).join(" ").trim();
	if (!flat) return "";
	const out: string[] = [];
	for (let i = 0; i < lines; i++) {
		const start = i * width;
		if (start >= flat.length) break;
		out.push(flat.slice(start, start + width));
	}
	if (flat.length > width * lines && out.length > 0) {
		out[out.length - 1] = out[out.length - 1].slice(0, width - 1) + "…";
	}
	return out.join("\n");
}
