import streamDeck from "@elgato/streamdeck";

import { TokenKey } from "./actions/token-key";
import { PromptKey } from "./actions/prompt-key";

streamDeck.logger.setLevel("info");

streamDeck.actions.registerAction(new TokenKey());
streamDeck.actions.registerAction(new PromptKey());

streamDeck.connect();
