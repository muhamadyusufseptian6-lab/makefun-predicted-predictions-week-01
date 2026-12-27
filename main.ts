// Sandbox entrypoint: copy PREDICTED.json to the output directory.
// Runs offline with no secrets; the live bot is bot.py on our own machine.
import { copyFileSync, existsSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const botDir = process.env.MAKEFUN_BOT_DIR ?? here;
const outputDir = process.env.MAKEFUN_OUTPUT_DIR ?? "/output";
mkdirSync(outputDir, { recursive: true });
const src = existsSync(join(botDir, "PREDICTED.json"))
  ? join(botDir, "PREDICTED.json")
  : join(here, "PREDICTED.json");
copyFileSync(src, join(outputDir, "PREDICTED.json"));
