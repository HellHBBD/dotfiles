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

const backupHeader = "Dotfiles /tmp decisions: backup";
const backupApproval = `${backupHeader}\nPLAN ${sha}`;
const cleanApproval = `Dotfiles /tmp decisions: clean apply\r\n PLAN ${sha} \t\r\nPLAN ${sha}\r\nWORKFLOWS STOPPED\r\n`;
const textPart = (text: string) => ({ type: "text", sessionID: "plan", text });
type TestPart = ReturnType<typeof textPart> & { synthetic?: boolean; ignored?: boolean };
const message = (parts: TestPart[], created: number, role = "user", sessionID = "plan") => ({
    info: { id: String(created), time: { created }, role, sessionID }, parts,
});

function apply(parts: string | TestPart[], operation: "CLEAN_SOURCE" | "ARCHIVE" | "REACTIVATE" = "ARCHIVE",
    others: ReturnType<typeof message>[] = []) {
    const ctx = {
        sessionID: "plan", worktree: "/tmp/opencode", abort: new AbortController().signal,
        ask: async () => { throw new Error("permission reached"); },
        messages: [message(typeof parts === "string" ? [textPart(parts)] : parts, 1), ...others],
    } as unknown as Parameters<typeof sessionTmp.execute>[1];
    return sessionTmp.execute({ action: "apply", selections: [{ path, operation }] }, ctx);
}

test("plan approval normalizes complete records across genuine text parts", async () => {
    for (const text of [backupApproval, `\r\n\t${backupHeader} \r\n\r\n\tPLAN\t${sha}\t\r\n`,
        `${backupApproval}\n PLAN\t${sha} \nPLAN ${sha}`]) {
        await expect(apply(text)).rejects.toThrow("permission reached");
    }
    await expect(apply([
        textPart(""), textPart(` \r\n${backupHeader}`),
        { ...textPart("<system-reminder>mode switch</system-reminder>"), synthetic: true },
        { ...textPart(`PLAN ${other}`), ignored: true }, textPart(" \r\n\t"), textPart(`\tPLAN ${sha}`),
    ])).rejects.toThrow("permission reached");
    await expect(apply(cleanApproval, "CLEAN_SOURCE")).rejects.toThrow("permission reached");
});

test("plan approval reports malformed records without repairing the reproduced 58-character digest", async () => {
    for (const id of [sha.slice(0, 58), sha + "a", sha.toUpperCase(), "z" + sha.slice(1), `${sha}\u00a0`]) {
        expect(await apply(`${backupHeader}\nPLAN ${id}`)).toContain("APPROVAL_INVALID_PLAN_FORMAT");
    }
    expect(await apply(`${backupApproval}\nPLAN ${sha.slice(0, 58)}`)).toContain("APPROVAL_INVALID_PLAN_FORMAT");
    expect(await apply([textPart(`${backupHeader}\nPLAN ${sha.slice(0, 58)}`), textPart(sha.slice(58))]))
        .toContain("APPROVAL_INVALID_PLAN_FORMAT");
    expect(await apply(`${backupApproval}\nPLAN ${other}`)).toContain("APPROVAL_MULTIPLE_DISTINCT_PLANS");
    expect(await apply([textPart(backupApproval), textPart("unrelated")])).toContain("APPROVAL_UNEXPECTED_RECORD");
    expect(await apply(`${backupApproval}\nWORKFLOWS STOPPED`)).toContain("APPROVAL_UNEXPECTED_RECORD");
    expect(await apply([textPart(backupApproval), { ...textPart(""), type: "file" }])).toContain("APPROVAL_UNEXPECTED_PART");
    expect(await apply(backupHeader)).toContain("APPROVAL_PLAN_MISSING");
    expect(await apply(`${backupHeader.replace("backup", "clean")}\nPLAN ${sha}`)).toContain("APPROVAL_HEADER_MISMATCH");
    expect(await apply(backupApproval, "REACTIVATE")).toContain("APPROVAL_HEADER_MISMATCH");
    expect(await apply(cleanApproval)).toContain("APPROVAL_HEADER_MISMATCH");
});

test("native plan authorization is scoped to the current genuine user message and session", async () => {
    expect(await apply("Dotfiles /tmp request: clean apply", "CLEAN_SOURCE")).toContain("No exact plan approval");
    expect(await apply("Dotfiles /tmp request: backup")).toContain("No exact plan approval");
    expect(await apply("Do it", "ARCHIVE", [message([textPart(backupApproval)], 0)])).toContain("APPROVAL_HEADER_MISSING");
    for (const role of ["assistant", "tool"]) {
        expect(await apply("Do it", "ARCHIVE", [message([textPart(backupApproval)], 2, role)]))
            .toContain("APPROVAL_HEADER_MISSING");
    }
    expect(await apply("Do it", "ARCHIVE", [message([textPart(backupApproval)], 2, "user", "other")]))
        .toContain("APPROVAL_HEADER_MISSING");
    expect(await apply(backupApproval, "ARCHIVE", [message([{ ...textPart("continue"), synthetic: true }], 2)]))
        .toContain("APPROVAL_HEADER_MISSING");
    expect(await apply([textPart(backupHeader), { ...textPart(`PLAN ${sha}`), synthetic: true }]))
        .toContain("APPROVAL_PLAN_MISSING");
    expect(await apply([textPart(backupHeader), { ...textPart(`PLAN ${sha}`), ignored: true }]))
        .toContain("APPROVAL_PLAN_MISSING");
    expect(await apply([textPart(backupApproval), { ...textPart(`PLAN ${other}`), sessionID: "other" }]))
        .toContain("APPROVAL_UNEXPECTED_PART");
});

test("restore decisions require exact REPLACE and preserve the save decision protocol", async () => {
    const heading = "Dotfiles /tmp decisions: restore";
    const opts = { action: "restore" as const };
    expect(await call(`${heading}\nKEEP ${sha} ${path}`, opts)).toContain("Malformed");
    expect(await call(`${heading}\nSKIP ${path}`, opts)).toContain("Skipped by the user");
    expect(await call(`${heading}\nREPLACE ${sha} ${other} ${path}x`, opts)).toContain("exact path");
    await expect(call(`${heading}\nREPLACE ${sha} ${other} ${path}`, opts)).rejects.toThrow("permission reached");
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
