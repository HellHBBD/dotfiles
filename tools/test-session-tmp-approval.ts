import { expect, test } from "bun:test";
import { createHash } from "node:crypto";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { join } from "node:path";
import sessionTmp from "../opencode/.config/opencode/tools/session_tmp";

const sha = "a".repeat(64);
const other = "b".repeat(64);
const path = "/tmp/內部 space.json";
const keep = `KEEP ${sha} ${path}`;
const header = "Dotfiles /tmp decisions: save";

function call(text: string, options: { path?: string; sha256?: string; action?: "save" | "restore" | "inventory";
    onAsk?: () => void; previous?: string } = {}) {
    const ctx = {
        sessionID: "test", worktree: "/tmp/opencode", abort: new AbortController().signal,
        ask: async () => { (options.onAsk ?? (() => { throw new Error("permission reached"); }))(); },
        messages: [...(options.previous ? [options.previous] : []), text].map((message, index) => ({
            info: { id: String(index), sessionID: "test", role: "user", time: { created: index } },
            parts: [{ type: "text", sessionID: "test", text: message }],
        })),
    } as unknown as Parameters<typeof sessionTmp.execute>[1];
    return sessionTmp.execute({ action: options.action ?? "save", path: options.path ?? path,
        sha256: options.sha256 ?? sha, classification: "UNCERTAIN" }, ctx);
}

for (const [name, text] of Object.entries({
    exact: `${header}\n${keep}`,
    "one trailing space": `${header}\n${keep} `,
    "multiple trailing spaces": `${header}\n${keep}   `,
    "trailing tab and blank final line": `${header}\n${keep}\t\n`,
    "CRLF, padded syntax, multiple blank lines": `\r\n \t${header} \t\r\n\tKEEP\t${sha}   ${path}\t \r\n\r\n \t\r\n`,
    "identical decisions": `${header}\n${keep}\n${keep}\t`,
})) {
    test(`approval reaches permissions: ${name}`, async () => {
        await expect(call(text)).rejects.toThrow("permission reached");
    });
}

test("rejects conflicting and malformed messages before permissions", async () => {
    for (const body of [`${keep}\nSKIP ${path}`, `${keep}\nKEEP ${other} ${path}`,
        `${keep}\nREPLACE ${other} ${sha} ${path}`, `REPLACE ${sha} ${other} ${path}\nREPLACE ${sha} ${sha} ${path}`]) {
        expect(await call(`${header}\n${body}`)).toContain("Conflicting");
    }
    for (const body of [`${keep}\nunrelated text`, `${keep}\n\x60\x60\x60`, `KEEP bad ${path}`,
        `KEEP ${sha} /tmp/../wrong`, `KEEP ${sha} "${path}" extra`]) {
        expect(await call(`${header}\n${body}`)).toContain("Malformed");
    }
    expect(await call(`${header}\n\n`)).toContain("No /tmp decisions");
    expect(await call(`${header}\nSKIP ${path}\nSKIP ${path} `)).toContain("Skipped by the user");
    expect(await call(`${header}\n${keep}`, { sha256: other })).toContain("SHA-256 differs");
    expect(await call(`${header}\n${keep}`, { path: `${path}x` })).toContain("exact path");
    expect(await call(`${header}\n${keep}`, { action: "restore" })).toContain("not authorized");
    expect(await call("Unrelated later message", { previous: `${header}\n${keep}` })).toContain("not authorized");
});

test("terminal spaces require explicit encoding and never rewrite tool arguments", async () => {
    const literal = `${path} `;
    const quoted = `KEEP ${sha} ${JSON.stringify(literal)}`;
    expect(await call(`${header}\n${keep} `, { path: literal })).toContain("exact path");
    await expect(call(`${header}\n${quoted}\t`, { path: literal })).rejects.toThrow("permission reached");
    expect(await call(`${header}\nSKIP ${path} \n${quoted}`, { path: literal })).toContain("Ambiguous");
    await expect(call(`${header}\n${keep}\nREPLACE ${sha} ${other} ${path}`)).rejects.toThrow("permission reached");
});

test("native plan authorization is scoped to the current genuine user message", async () => {
    const approval = `Dotfiles /tmp decisions: clean apply\r\n PLAN ${sha} \t\r\nPLAN ${sha}\r\nWORKFLOWS STOPPED\r\n`;
    const invoke = (text: string, operation: "CLEAN_SOURCE" | "ARCHIVE", previous?: string) => {
        const ctx = {
            sessionID: "plan", worktree: "/tmp/opencode", abort: new AbortController().signal,
            ask: async () => { throw new Error("permission reached"); },
            messages: [...(previous ? [previous] : []), text].map((message, index) => ({
                info: { id: String(index), sessionID: "plan", role: "user", time: { created: index } },
                parts: [{ type: "text", sessionID: "plan", text: message }],
            })),
        } as unknown as Parameters<typeof sessionTmp.execute>[1];
        return sessionTmp.execute({ action: "apply", selections: [{ path, operation }] }, ctx);
    };
    expect(await invoke("Dotfiles /tmp request: clean apply", "CLEAN_SOURCE")).toContain("No exact plan approval");
    expect(await invoke("Dotfiles /tmp request: backup", "ARCHIVE")).toContain("No exact plan approval");
    expect(await invoke("Do it", "CLEAN_SOURCE", approval)).toContain("not authorized");
    expect(await invoke(`${approval}unrelated`, "CLEAN_SOURCE")).toContain("Malformed");
    expect(await invoke(`${approval}PLAN ${other}`, "CLEAN_SOURCE")).toContain("Malformed");
    expect(await invoke(`Dotfiles /tmp decisions: backup\nPLAN ${sha}`, "CLEAN_SOURCE")).toContain("Invalid");
    expect(await invoke(approval, "ARCHIVE")).toContain("Invalid");
    await expect(invoke(approval, "CLEAN_SOURCE")).rejects.toThrow("permission reached");
    await expect(invoke(`Dotfiles /tmp decisions: backup\nPLAN ${sha}`, "ARCHIVE")).rejects.toThrow("permission reached");
});

test("isolated native workflow: ambiguity, save, repeated decision, stale bytes and filesystem errors", async () => {
    const parent = process.env.SESSION_TMP_TEST_HOME;
    if (!parent) throw new Error("Set SESSION_TMP_TEST_HOME to a writable directory on a persistent filesystem");
    const home = await mkdtemp(join(parent, "approval-home."));
    const source = await mkdtemp("/tmp/opencode/tmp-approval-test.");
    try {
        // Import after selecting a disposable HOME: the tool captures homedir at module load.
        const command = [process.execPath, "-e", `
            import run from ${JSON.stringify(new URL("../opencode/.config/opencode/tools/session_tmp.ts", import.meta.url).pathname)};
            const { text, path, sha256 } = await new Response(Bun.stdin.stream()).json();
            console.log(await run.execute({ action: "save", classification: "UNCERTAIN", path, sha256 }, {
                sessionID: "test", worktree: "/tmp/opencode", abort: new AbortController().signal,
                ask: async () => {}, messages: [{ info: { id: "1", sessionID: "test", role: "user", time: { created: 1 } },
                    parts: [{ type: "text", sessionID: "test", text }] }],
            }));
        `];
        const target = join(source, "résumé with space.json");
        const literal = `${target} `;
        const bytes = "Same content.\n";
        const sha256 = createHash("sha256").update(bytes).digest("hex");
        const run = async (p: string, text: string) => {
            const proc = Bun.spawn(command, { env: { ...process.env, HOME: home }, stdin: "pipe", stdout: "pipe" });
            proc.stdin.write(JSON.stringify({ path: p, text, sha256 }));
            proc.stdin.end();
            const response = JSON.parse(await new Response(proc.stdout).text());
            expect(await proc.exited).toBe(0);
            return response;
        };
        await writeFile(target, bytes);
        await writeFile(literal, bytes);
        const backup = join(home, "tmp", target.slice(5));
        const manifest = join(home, "tmp/.opencode-tmp-manifest.json");
        const plain = `${header}\r\nKEEP ${sha256} ${target} \t\r\n\r\n`;
        const exact = `${header}\nKEEP ${sha256} ${JSON.stringify(target)}`;
        expect((await run(target, plain)).result).toBe("ambiguous approval");
        await mkdir(backup, { recursive: true });
        await Bun.sleep(2100);
        expect((await run(target, exact)).reason).toContain("regular file");
        await rm(backup, { recursive: true });
        expect((await run(target, exact)).result).toBe("saved");
        const before = await readFile(manifest, "utf8");
        expect((await run(target, `${exact}\nKEEP ${sha256} ${JSON.stringify(target)}\t`)).result).toBe("unchanged");
        expect(await readFile(manifest, "utf8")).toBe(before);
        expect(await readFile(backup, "utf8")).toBe(bytes);
        expect(Object.keys(JSON.parse(before).files)).toEqual([target.slice(5)]);
        expect((await run(literal, `${header}\nKEEP ${sha256} ${JSON.stringify(literal)} `)).result).toBe("saved");
        expect(await readFile(`${backup} `, "utf8")).toBe(bytes);
        await writeFile(target, "Changed bytes.\n");
        await Bun.sleep(2100);
        expect((await run(target, exact)).reason).toBe("file differs from reviewed snapshot");
        expect(await readFile(backup, "utf8")).toBe(bytes);
    } finally {
        await rm(source, { recursive: true });
        await rm(home, { recursive: true });
    }
}, 15_000);
