/**
 * One shared 1 Hz poll of /registers/state, fanned out to every visible
 * key. Runs only while at least one key is on screen (onWillAppear /
 * onWillDisappear drive subscribe/unsubscribe). `state === null` means
 * the server is unreachable — keys render "?" and we keep polling.
 *
 * refreshNow() is called after every press so the whole deck reflects a
 * mutation immediately instead of waiting for the next tick.
 */

import streamDeck from "@elgato/streamdeck";
import { getState, type RegistersState } from "./localai";

export type StateListener = (state: RegistersState | null) => void | Promise<void>;

const listeners = new Map<string, StateListener>();
let timer: ReturnType<typeof setInterval> | undefined;
let lastState: RegistersState | null = null;
let wasReachable = true;
let ticking = false;

async function tick(): Promise<void> {
	if (ticking) return; // a slow request must not pile up behind the interval
	ticking = true;
	try {
		lastState = await getState();
		wasReachable = true;
	} catch (e) {
		if (wasReachable) streamDeck.logger.warn(`LocalAI server unreachable: ${e}`);
		wasReachable = false;
		lastState = null;
	} finally {
		ticking = false;
	}
	for (const fn of listeners.values()) {
		try {
			await fn(lastState);
		} catch (e) {
			streamDeck.logger.error(`state listener failed: ${e}`);
		}
	}
}

export function subscribe(id: string, fn: StateListener): void {
	listeners.set(id, fn);
	if (lastState !== null) void fn(lastState);
	if (timer === undefined) {
		timer = setInterval(() => void tick(), 1_000);
		void tick();
	}
}

export function unsubscribe(id: string): void {
	listeners.delete(id);
	if (listeners.size === 0 && timer !== undefined) {
		clearInterval(timer);
		timer = undefined;
	}
}

export function refreshNow(): Promise<void> {
	return tick();
}

export function currentState(): RegistersState | null {
	return lastState;
}
