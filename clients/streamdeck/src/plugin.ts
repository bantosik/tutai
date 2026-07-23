import streamDeck from "@elgato/streamdeck";

import { TokenKey } from "./actions/token-key";
import { PromptKey } from "./actions/prompt-key";
import { SkillKey } from "./actions/skill-key";

streamDeck.logger.setLevel("info");

streamDeck.actions.registerAction(new TokenKey());
streamDeck.actions.registerAction(new PromptKey());
streamDeck.actions.registerAction(new SkillKey());

streamDeck.connect();
