import streamDeck, {
	action,
	type KeyAction,
	type KeyDownEvent,
	type DidReceiveSettingsEvent,
	type SendToPluginEvent,
	SingletonAction,
	type WillAppearEvent,
} from "@elgato/streamdeck";
import type { JsonValue } from "@elgato/utils";

import { listSkills, runSkill } from "../localai";
import { wrapTitle } from "../titles";

type SkillSettings = { skill?: string; transcript?: string };

/**
 * A "run skill" key: fires one kind:llm skill directly via POST
 * /skills/run — no voice, no composer. The skill reads the current
 * clipboard exactly like the voice path, so "copy snippet → press key"
 * replaces "copy snippet → say the trigger". The optional transcript
 * setting fills the {transcript} placeholder (the key's parameters).
 * Stateless by design: no poller subscription, the key just shows the
 * configured skill name and ok/alert feedback per press.
 */
@action({ UUID: "com.localai.registers.skill" })
export class SkillKey extends SingletonAction<SkillSettings> {
	override async onWillAppear(ev: WillAppearEvent<SkillSettings>): Promise<void> {
		if (!ev.action.isKey()) return;
		await this.render(ev.action, ev.payload.settings);
	}

	override async onDidReceiveSettings(ev: DidReceiveSettingsEvent<SkillSettings>): Promise<void> {
		if (!ev.action.isKey()) return;
		await this.render(ev.action, ev.payload.settings);
	}

	/** sdpi-components datasource: the PI's <sdpi-select datasource="getSkills">
	 * asks for options — active kind:llm skills from /skills. */
	override async onSendToPlugin(ev: SendToPluginEvent<JsonValue, SkillSettings>): Promise<void> {
		const payload = ev.payload as { event?: string } | null;
		if (payload?.event !== "getSkills") return;
		const items: { value: string; label: string }[] = [];
		try {
			for (const s of await listSkills()) {
				if (s.dispatch_kind === "llm" && s.active) {
					items.push({ value: s.name, label: s.name });
				}
			}
		} catch (e) {
			streamDeck.logger.warn(`getSkills: server unreachable: ${e}`);
		}
		await streamDeck.ui.sendToPropertyInspector({ event: "getSkills", items });
	}

	override async onKeyDown(ev: KeyDownEvent<SkillSettings>): Promise<void> {
		if (!ev.action.isKey()) return;
		const { skill, transcript } = ev.payload.settings;
		if (!skill) {
			await ev.action.showAlert();
			return;
		}
		await ev.action.setTitle(`▶\n${wrapTitle(skill, 9, 2)}\n…`);
		try {
			const res = await runSkill(skill, transcript ?? "");
			// `empty` = the skill ran but produced nothing useful (stale
			// clipboard) — the server already explained via notification.
			if (res.ok) {
				await ev.action.showOk();
			} else {
				streamDeck.logger.warn(`run ${skill} → empty (${res.note})`);
				await ev.action.showAlert();
			}
		} catch (e) {
			streamDeck.logger.error(`run ${skill} failed: ${e}`);
			await ev.action.showAlert();
		}
		await this.render(ev.action, ev.payload.settings);
	}

	private async render(key: KeyAction<SkillSettings>, settings: SkillSettings): Promise<void> {
		const name = settings.skill ?? "";
		await key.setTitle(name ? `▶\n${wrapTitle(name, 9, 2)}` : "(wybierz\nskill)");
	}
}
