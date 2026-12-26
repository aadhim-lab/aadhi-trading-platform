// Copies the user guide into the web app. docs/user-guide.md is the only source: the phone app
// and GitHub show the same file, so nothing written here is committed.
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const web = join(dirname(fileURLToPath(import.meta.url)), "..");
const markdown = readFileSync(join(web, "..", "..", "docs", "user-guide.md"), "utf8");
mkdirSync(join(web, "src", "content"), { recursive: true });
writeFileSync(join(web, "src", "content", "user-guide.json"), JSON.stringify({ markdown }));
