/**
 * Tiny HTTP client for the LocalAI server (FastAPI on 127.0.0.1:8765).
 * The plugin is a pure HTTP consumer: register state comes from
 * GET /registers/state, every key press is a POST /registers/press
 * token. Register-file sync with the menu app / web console is the
 * server's job (shared registers.json) — nothing to do here.
 */

const BASE = "http://127.0.0.1:8765";

export type ComposerSlot = {
	key: string;
	label: string | null;
	filled: string[];
	variadic: boolean;
	pair: boolean;
	optional: boolean;
	next_hint?: string;
};

export type ComposerState = {
	active: boolean;
	seq: number;
	op?: string;
	inplace?: boolean;
	slots?: ComposerSlot[];
	picked?: string[];
	pickable?: { reg: boolean; reg_empty: boolean; lib: boolean; pseudo: boolean };
	can_run?: boolean;
	composed?: string;
};

export type RegistersState = {
	ring: string[];
	named: Record<string, string>;
	skills: Record<string, string>;
	clip_preview: string;
	last_preview: string;
	composer: ComposerState;
};

export type PressResponse = {
	ok: boolean;
	completed?: boolean;
	command?: string;
	error?: string;
	hint?: string;
	exec?: { ok: boolean; status?: string; error?: string; op?: string };
	composer: ComposerState;
};

export async function getState(): Promise<RegistersState> {
	const res = await fetch(`${BASE}/registers/state`, { signal: AbortSignal.timeout(2_000) });
	if (!res.ok) throw new Error(`state HTTP ${res.status}`);
	return (await res.json()) as RegistersState;
}

/** APL/ABS run a local LLM — a press that completes one can take a
 * couple of minutes on a cold cache, hence the long timeout. */
export async function press(token: string): Promise<PressResponse> {
	const res = await fetch(`${BASE}/registers/press`, {
		method: "POST",
		headers: { "Content-Type": "application/json" },
		body: JSON.stringify({ token }),
		signal: AbortSignal.timeout(180_000),
	});
	if (!res.ok) throw new Error(`press HTTP ${res.status}`);
	return (await res.json()) as PressResponse;
}
