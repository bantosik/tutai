import streamDeck, {
	action,
	type KeyAction,
	type KeyDownEvent,
	type DidReceiveSettingsEvent,
	SingletonAction,
	type WillAppearEvent,
	type WillDisappearEvent,
} from "@elgato/streamdeck";

import { press, type RegistersState } from "../localai";
import { refreshNow, subscribe, unsubscribe } from "../poller";
import { wrapTitle } from "../titles";

const OPCODES = new Set([
	"MOV", "SET", "APL", "FEW", "ABS", "CAT", "SWP", "STO", "OUT", "PASTE", "CLR", "SHOW",
]);
const LLM_OPS = new Set(["APL", "ABS"]);

type TokenSettings = { token?: string };

/**
 * One key of the register machine, configured with a single `token`
 * setting: an opcode, `r0`–`r7`, `%clip`/`%last`, or a control
 * (GO / CANCEL / INPLACE). Press = POST /registers/press; the shared
 * poller keeps the title live (register previews) and state 1 (the
 * accent image) marks composer membership — active opcode, picked
 * operands, toggled INPLACE, runnable GO.
 */
@action({ UUID: "com.localai.registers.token" })
export class TokenKey extends SingletonAction<TokenSettings> {
	private instances = new Map<string, { key: KeyAction<TokenSettings>; token: string }>();

	override onWillAppear(ev: WillAppearEvent<TokenSettings>): void {
		if (!ev.action.isKey()) return;
		const key = ev.action;
		this.instances.set(key.id, { key, token: ev.payload.settings.token ?? "" });
		subscribe(key.id, (state) => this.render(key.id, state));
	}

	override onWillDisappear(ev: WillDisappearEvent<TokenSettings>): void {
		unsubscribe(ev.action.id);
		this.instances.delete(ev.action.id);
	}

	override async onDidReceiveSettings(ev: DidReceiveSettingsEvent<TokenSettings>): Promise<void> {
		const inst = this.instances.get(ev.action.id);
		if (inst) inst.token = ev.payload.settings.token ?? "";
		await refreshNow();
	}

	override async onKeyDown(ev: KeyDownEvent<TokenSettings>): Promise<void> {
		if (!ev.action.isKey()) return;
		const token = ev.payload.settings.token ?? "";
		if (!token) {
			await ev.action.showAlert();
			return;
		}
		// LLM ops can take minutes — show something while we wait. The
		// refresh below repaints every key regardless of outcome.
		if (LLM_OPS.has(token) || token === "GO") await ev.action.setTitle("✦…");
		try {
			const res = await press(token);
			if (!res.ok) {
				streamDeck.logger.warn(`press ${token} → ${res.error ?? res.exec?.error}`);
				await ev.action.showAlert();
			} else if (res.completed) {
				await ev.action.showOk();
			}
		} catch (e) {
			streamDeck.logger.error(`press ${token} failed: ${e}`);
			await ev.action.showAlert();
		}
		await refreshNow();
	}

	private async render(id: string, state: RegistersState | null): Promise<void> {
		const inst = this.instances.get(id);
		if (!inst) return;
		const { key, token } = inst;
		if (!token) {
			await key.setTitle("(ustaw\ntoken)");
			await key.setState(0);
			return;
		}
		if (state === null) {
			await key.setTitle(`${token}\n?`);
			await key.setState(0);
			return;
		}
		const c = state.composer;
		const picked = c.active ? (c.picked ?? []) : [];
		let title = token;
		let lit = false;

		if (/^r\d$/.test(token)) {
			const preview = wrapTitle(state.ring[Number(token.slice(1))] ?? "");
			title = `${token}\n${preview || "—"}`;
			lit = picked.includes(token);
		} else if (token === "%clip" || token === "%last") {
			const preview = wrapTitle(token === "%clip" ? state.clip_preview : state.last_preview);
			title = `${token}\n${preview || "—"}`;
			lit = picked.includes(token);
		} else if (token === "GO") {
			title = c.active ? wrapTitle(c.composed ?? "", 9, 3) : "GO";
			lit = c.active && !!c.can_run;
		} else if (token === "CANCEL") {
			title = "✕";
		} else if (token === "INPLACE") {
			title = "!\nw miejscu";
			lit = c.active && !!c.inplace;
		} else if (OPCODES.has(token)) {
			title = LLM_OPS.has(token) ? `${token}\n✦` : token;
			lit = c.active && c.op === token;
		}
		await key.setTitle(title);
		await key.setState(lit ? 1 : 0);
	}
}
