import streamDeck, {
	action,
	type KeyAction,
	type KeyDownEvent,
	type DidReceiveSettingsEvent,
	type SendToPluginEvent,
	SingletonAction,
	type WillAppearEvent,
	type WillDisappearEvent,
} from "@elgato/streamdeck";
import type { JsonValue } from "@elgato/utils";

import { getState, press, type RegistersState } from "../localai";
import { refreshNow, subscribe, unsubscribe } from "../poller";
import { wrapTitle } from "../titles";

type PromptSettings = { name?: string };

/**
 * A stored-prompt key: one @name from the named library or a kind:llm
 * skill, chosen in the property inspector (the dropdown is populated
 * live from /registers/state via the sdpi-components datasource
 * protocol). Idle press starts APL with the prompt as code — prompt
 * key then %clip is a two-tap "apply to clipboard".
 */
@action({ UUID: "com.localai.registers.prompt" })
export class PromptKey extends SingletonAction<PromptSettings> {
	private instances = new Map<string, { key: KeyAction<PromptSettings>; name: string }>();

	override onWillAppear(ev: WillAppearEvent<PromptSettings>): void {
		if (!ev.action.isKey()) return;
		const key = ev.action;
		this.instances.set(key.id, { key, name: ev.payload.settings.name ?? "" });
		subscribe(key.id, (state) => this.render(key.id, state));
	}

	override onWillDisappear(ev: WillDisappearEvent<PromptSettings>): void {
		unsubscribe(ev.action.id);
		this.instances.delete(ev.action.id);
	}

	override async onDidReceiveSettings(ev: DidReceiveSettingsEvent<PromptSettings>): Promise<void> {
		const inst = this.instances.get(ev.action.id);
		if (inst) inst.name = ev.payload.settings.name ?? "";
		await refreshNow();
	}

	/** sdpi-components datasource: the PI's <sdpi-select datasource="getPrompts">
	 * asks us for its options — saved names first, then non-shadowed skills. */
	override async onSendToPlugin(ev: SendToPluginEvent<JsonValue, PromptSettings>): Promise<void> {
		const payload = ev.payload as { event?: string } | null;
		if (payload?.event !== "getPrompts") return;
		const items: { value: string; label: string }[] = [];
		try {
			const state = await getState();
			for (const n of Object.keys(state.named).sort()) {
				items.push({ value: n, label: `@${n}` });
			}
			for (const n of Object.keys(state.skills).sort()) {
				if (!(n in state.named)) items.push({ value: n, label: `@${n} (skill)` });
			}
		} catch (e) {
			streamDeck.logger.warn(`getPrompts: server unreachable: ${e}`);
		}
		await streamDeck.ui.sendToPropertyInspector({ event: "getPrompts", items });
	}

	override async onKeyDown(ev: KeyDownEvent<PromptSettings>): Promise<void> {
		if (!ev.action.isKey()) return;
		const name = ev.payload.settings.name ?? "";
		if (!name) {
			await ev.action.showAlert();
			return;
		}
		try {
			const res = await press(`@${name}`);
			if (!res.ok) {
				streamDeck.logger.warn(`press @${name} → ${res.error ?? res.exec?.error}`);
				await ev.action.showAlert();
			} else if (res.completed) {
				await ev.action.showOk();
			}
		} catch (e) {
			streamDeck.logger.error(`press @${name} failed: ${e}`);
			await ev.action.showAlert();
		}
		await refreshNow();
	}

	private async render(id: string, state: RegistersState | null): Promise<void> {
		const inst = this.instances.get(id);
		if (!inst) return;
		const { key, name } = inst;
		if (!name) {
			await key.setTitle("(wybierz\nprompt)");
			await key.setState(0);
			return;
		}
		if (state === null) {
			await key.setTitle(`@${wrapTitle(name)}\n?`);
			await key.setState(0);
			return;
		}
		const c = state.composer;
		const picked = c.active ? (c.picked ?? []) : [];
		await key.setTitle(`@\n${wrapTitle(name, 9, 2)}`);
		await key.setState(picked.includes(`@${name}`) ? 1 : 0);
	}
}
