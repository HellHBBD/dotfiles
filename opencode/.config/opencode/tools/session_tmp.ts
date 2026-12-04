import { spawn } from "node:child_process";
import { homedir } from "node:os";
import { dirname, join, relative, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { tool, type ToolContext } from "@opencode-ai/plugin";

const helper = fileURLToPath(new URL("../scripts/session-tmp.py", import.meta.url));
const backup = join(homedir(), "tmp");
const manifest = join(backup, ".opencode-tmp-manifest.json");
const lifecycle = join(backup, ".opencode-tmp-lifecycle.json");
const legacyName = /^\.opencode-tmp-ses_[a-f0-9]{12}[a-zA-Z0-9]{14}\.json$/;
const archiveName = /^backup-[0-9]{4,8}(?:-[0-9]{6})?$/;
const hash = /^[a-f0-9]{64}$/;

function safe(path: unknown): path is string {
    return typeof path === "string" && path.startsWith("/tmp/") && Buffer.byteLength(path) <= 1024 &&
        path.slice(5).split("/").every((p) => p && p !== "." && p !== ".." && !p.startsWith(".opencode-tmp-") &&
            !/[\p{C}\\*?\[\]{}]/u.test(p));
}

type Part = { type: string; sessionID: string; text?: string; synthetic?: boolean; ignored?: boolean };
type Message = { info: { id: string; sessionID: string; role: string; time: { created: number } }; parts: Part[] };
type Mode = "status" | "save" | "restore" | "backup" | "clean";
type Decision = { keep?: string; skip?: boolean; replace?: [string, string]; padding: number };

type Request = { mode: Mode; decisions?: Map<string, Decision>; approval?: string; confirmedIdle?: boolean } | { error: string };

function currentRequest(ctx: ToolContext): Request | undefined {
    // 1.19.5 passes the native transcript through, although the legacy SDK type omits it.
    const history = (ctx as ToolContext & { messages?: Message[] }).messages;
    if (!Array.isArray(history)) return;
    const user = history.filter((m) => m.info.sessionID === ctx.sessionID && m.info.role === "user")
        .reduce<Message | undefined>((latest, m) =>
            !latest || m.info.time.created > latest.info.time.created ||
            (m.info.time.created === latest.info.time.created && m.info.id > latest.info.id) ? m : latest, undefined);
    const parts = user?.parts.filter((p) => p.type === "text" && p.sessionID === ctx.sessionID && !p.synthetic && !p.ignored);
    const text = parts?.[0]?.text;
    if (!text) return;
    const lines = text.split(/\r?\n/);
    const slash = /^Dotfiles \/tmp request:[ \t]*(status|save|restore|backup|clean(?:[ \t]+apply)?)?[ \t]*$/.exec(lines[0]);
    if (slash) return { mode: (slash[1]?.split(/[ \t]+/)[0] ?? "status") as Mode };

    const header = lines.findIndex((line) => /[^ \t]/.test(line));
    if (header < 0) return;
    const head = lines[header].replace(/^[ \t]+/, "");
    if (!head.startsWith("Dotfiles /tmp decisions:")) return;
    const apply = /^Dotfiles \/tmp decisions:[ \t]*(backup|clean[ \t]+apply)[ \t]*$/.exec(head);
    if (apply) {
        const mode = apply[1] === "backup" ? "backup" : "clean";
        const records = [...new Set(lines.slice(header + 1).map((line) => line.replace(/^[ \t]+|[ \t]+$/g, "")).filter(Boolean))];
        const plans = records.filter((line) => /^PLAN[ \t]+[a-f0-9]{64}$/.test(line));
        const idle = mode === "clean" && records.includes("WORKFLOWS STOPPED");
        if (parts?.slice(1).some((p) => p.text?.trim()) || plans.length !== 1 || records.length !== (idle ? 2 : 1)) {
            return { error: "Malformed /tmp plan approval: supply one exact PLAN digest and only the source-quiescence confirmation if requested." };
        }
        return { mode, approval: plans[0].split(/[ \t]+/)[1], confirmedIdle: idle };
    }
    const followup = /^Dotfiles \/tmp decisions:[ \t]*(save|restore)[ \t]*$/.exec(head);
    if (!followup || parts?.slice(1).some((p) => p.text?.trim())) {
        return { error: "Malformed /tmp approval: expected one text block headed by 'Dotfiles /tmp decisions: save' or 'restore'." };
    }
    const mode = followup[1] as Mode;
    const decisions = new Map<string, Decision>();
    let count = 0;
    for (let index = header + 1; index < lines.length; index++) {
        const raw = lines[index].replace(/^[ \t]+/, "");
        const line = raw.replace(/[ \t]+$/, "");
        if (!line) continue;
        if (++count > 100) return { error: "Malformed /tmp approval: at most 100 decision lines per message." };
        const keep = /^KEEP[ \t]+([a-f0-9]{64})[ \t]+(.+)$/.exec(line);
        const skip = /^SKIP[ \t]+(.+)$/.exec(line);
        const replace = /^REPLACE[ \t]+([a-f0-9]{64})[ \t]+([a-f0-9]{64})[ \t]+(.+)$/.exec(line);
        let path: unknown = keep?.[2] ?? skip?.[1] ?? replace?.[3];
        // A JSON string encodes the exact filename, including terminal spaces.
        // Plain syntax ignores padding, but the helper checks for competing literal spellings.
        let padding = 0;
        if (typeof path === "string" && path.startsWith('"')) {
            try { path = JSON.parse(path); } catch { path = undefined; }
        } else {
            padding = Math.min(255, /^ +/.exec(raw.slice(line.length))?.[0].length ?? 0);
        }
        if (!safe(path) || (keep && mode !== "save")) {
            return { error: `Malformed /tmp approval on line ${index + 1}: expected a decision for an exact safe /tmp path and lowercase SHA-256 where required.` };
        }
        const choice = decisions.get(path) ?? { padding: 0 };
        if ((skip && (choice.keep || choice.replace)) || (!skip && choice.skip) ||
            (keep && ((choice.keep && choice.keep !== keep[1]) || (choice.replace && choice.replace[0] !== keep[1]))) ||
            (replace && ((choice.keep && choice.keep !== replace[1]) ||
                (choice.replace && (choice.replace[0] !== replace[1] || choice.replace[1] !== replace[2]))))) {
            return { error: `Conflicting /tmp approval on line ${index + 1}: use one decision per path, with matching source hashes for KEEP and REPLACE.` };
        }
        if (keep) choice.keep = keep[1];
        if (skip) choice.skip = true;
        if (replace) choice.replace = [replace[1], replace[2]];
        choice.padding = Math.max(choice.padding, padding);
        decisions.set(path, choice);
    }
    if (!count) return { error: "No /tmp decisions provided: the approval header has no decision lines." };
    for (const path of decisions.keys()) {
        const base = path.replace(/ +$/, "");
        if (base !== path && (decisions.get(base)?.padding ?? 0) >= path.length - base.length) {
            return { error: "Ambiguous /tmp approval: a padded plain path overlaps a JSON-quoted path. Quote both paths explicitly." };
        }
    }
    return { mode, decisions };
}

async function ask(ctx: ToolContext, permission: string, patterns: string[]) {
    await ctx.ask({ permission, patterns, always: patterns, metadata: { feature: "/tmp" } });
}

async function access(ctx: ToolContext, permission: "list" | "read" | "edit", target: string) {
    const rel = relative(ctx.worktree, target);
    if (rel === ".." || rel.startsWith(`..${sep}`)) {
        await ask(ctx, "external_directory", [`${permission === "list" ? target : dirname(target)}/*`, target]);
    }
    await ask(ctx, permission, [...new Set([rel, target])]);
}

function run(input: object, signal: AbortSignal): Promise<string> {
    return new Promise((resolve) => {
        const child = spawn("/usr/bin/python3", ["-I", "-B", helper], { signal, timeout: 15_000 });
        let output = "";
        child.stdout.setEncoding("utf8");
        child.stdout.on("data", (chunk: string) => { output += chunk; });
        child.stderr.resume();
        child.on("error", () => resolve("Temporary-file helper unavailable or interrupted."));
        child.stdin.on("error", () => {});
        child.stdin.end(JSON.stringify(input));
        child.on("close", (code) => resolve(code === 0 && output ? output : "Temporary-file helper failed or was interrupted."));
    });
}

export default tool({
    description: "Inventory and manage valuable /tmp files globally, only inside the Dotfiles /tmp command or its explicit decision follow-up.",
    args: {
        action: tool.schema.enum(["inventory", "discover", "inspect", "save", "restore", "audit", "plan", "apply"]),
        keywords: tool.schema.array(tool.schema.string().min(3).max(48)).max(10).optional(),
        directory: tool.schema.string().optional().describe("For discover: exact directory, default /tmp. Queue returned directories."),
        offset: tool.schema.number().int().min(0).optional(),
        revision: tool.schema.string().optional().describe("Use with next_offset from the same listing and keywords."),
        path: tool.schema.string().optional().describe("Exact absolute /tmp path."),
        sha256: tool.schema.string().optional().describe("Exact reviewed SHA-256 required for save."),
        classification: tool.schema.enum(["KEEP", "UNCERTAIN"]).optional().describe("For save only. UNCERTAIN requires a separate exact user decision."),
        task: tool.schema.string().max(120).optional().describe("Label for the proposed task; reuse exactly when applying."),
        selections: tool.schema.array(tool.schema.object({
            path: tool.schema.string(),
            operation: tool.schema.enum(["ARCHIVE", "CLEAN_SOURCE", "RETIRE_ACTIVE", "CLEAN_BOTH", "RECONCILE", "REACTIVATE"]),
        })).min(1).max(25).optional().describe("Exact proposed path/operation pairs. Apply recomputes the user-approved plan."),
    },
    async execute({ action, path, sha256, offset = 0, revision, keywords, directory, classification, task, selections }, ctx) {
        const request = currentRequest(ctx);
        if (request && "error" in request) return request.error;
        const planning = action === "audit" || action === "plan" || action === "apply";
        if (!request || !(action === "inventory" || (["discover", "inspect"].includes(action) && request.mode !== "restore") ||
            action === request.mode || (planning && (request.mode === "backup" || request.mode === "clean" ||
                (request.mode === "status" && action === "audit"))))) {
            return "Action not authorized by the current /tmp request.";
        }
        if (action === "apply" && !request.approval) return "No exact plan approval; this request cannot write or remove files.";
        const scope = directory ?? "/tmp";
        if (action === "discover" && scope !== "/tmp" && !safe(scope)) return "Invalid exact /tmp directory.";
        if (!["discover", "inventory", "plan", "apply"].includes(action) && !safe(path)) return "Invalid exact /tmp path.";
        if ((action === "plan" || action === "apply") && (!selections?.length || selections.some((s) => !safe(s.path) ||
            (request.mode === "backup") !== (s.operation === "ARCHIVE")) || new Set(selections.map((s) => s.path)).size !== selections.length)) {
            return "Invalid or duplicate exact paths/operations for this plan.";
        }
        if (action === "save" && (!hash.test(sha256 ?? "") || !classification)) return "Supply the reviewed SHA-256 and classification.";

        const choice = path ? request.decisions?.get(path) : undefined;
        if (request.decisions && (action === "save" || action === "restore")) {
            if (!choice) return "No /tmp approval for this exact path in the current decision message.";
            if (choice.skip) return "Skipped by the user's /tmp decision; no changes made.";
            if (action === "save" && choice.keep !== sha256 && choice.replace?.[0] !== sha256) {
                return "The requested SHA-256 differs from the user's /tmp approval for this path.";
            }
            if (action === "restore" && !choice.replace) return "No /tmp REPLACE approval for this restore path.";
        }
        if (action === "save" && classification === "UNCERTAIN" && (!choice?.keep || choice.keep !== sha256)) {
            return "Uncertain file left untouched; no matching user KEEP decision.";
        }

        await ask(ctx, "session_tmp", [action]);
        if (action === "discover") {
            await access(ctx, "list", scope);
            await access(ctx, "read", scope);
            return run({ action, scope, offset, revision, keywords }, ctx.abort);
        }

        await access(ctx, "read", manifest);
        await access(ctx, "read", lifecycle);
        let legacy: string[] = [];
        let archives: string[] = [];
        if (action !== "inspect") {
            await access(ctx, "list", backup);
            const raw = await run({ action: "legacy_list", include_archives: planning || action === "save" }, ctx.abort);
            let listing: { names?: string[]; archives?: string[] };
            try { listing = JSON.parse(raw); } catch { return raw; }
            if (!Array.isArray(listing.names) || listing.names.length > 32 || !listing.names.every((name) => legacyName.test(name))) return raw;
            legacy = listing.names;
            if (!Array.isArray(listing.archives) || listing.archives.length > 32 || !listing.archives.every((name) => archiveName.test(name))) return raw;
            archives = listing.archives;
            for (const name of legacy) await access(ctx, "read", join(backup, name));
        }

        if (planning) {
            const paths = action === "audit" ? [path!] : selections!.map((s) => s.path);
            for (const candidate of paths) {
                await access(ctx, "read", candidate);
                await access(ctx, "read", join(backup, candidate.slice(5)));
                for (const name of archives) await access(ctx, "read", join(backup, name, candidate.slice(5)));
            }
            const base = { action, mode: request.mode, path, task, selections, legacy, archives };
            if (action !== "apply") return run(base, ctx.abort);
            const preview = await run({ ...base, action: "plan" }, ctx.abort);
            let verified: { plan_id?: string; requires_quiet_confirmation?: boolean;
                rows?: { path: string; operation: string; recovery_archive?: string }[] };
            try { verified = JSON.parse(preview); } catch { return preview; }
            if (!verified.plan_id) return preview;
            if (verified.plan_id !== request.approval) return "Stale or mismatched /tmp plan approval; no changes made.";
            if (verified.requires_quiet_confirmation && !request.confirmedIdle) return "Source cleanup requires WORKFLOWS STOPPED in the exact approval.";
            const archive = request.mode === "backup" ? `backup-${new Date().toISOString().slice(0, 19).replace(/[-:]/g, "").replace("T", "-")}` : undefined;
            if (archive && verified.rows?.some((row) => !row.recovery_archive)) await access(ctx, "edit", join(backup, archive));
            for (const item of selections!) {
                if (item.operation === "ARCHIVE" && archive && verified.rows?.some((row) => row.path === item.path && !row.recovery_archive)) {
                    await access(ctx, "edit", join(backup, archive, item.path.slice(5)));
                }
                if (["CLEAN_SOURCE", "CLEAN_BOTH"].includes(item.operation)) await access(ctx, "edit", item.path);
                if (["RETIRE_ACTIVE", "CLEAN_BOTH", "REACTIVATE"].includes(item.operation)) await access(ctx, "edit", join(backup, item.path.slice(5)));
            }
            if (selections!.some((s) => ["RETIRE_ACTIVE", "CLEAN_BOTH", "RECONCILE", "REACTIVATE"].includes(s.operation))) {
                await access(ctx, "edit", lifecycle);
            }
            if (selections!.some((s) => s.operation === "REACTIVATE")) await access(ctx, "edit", manifest);
            return run({ ...base, archive, approval: request.approval, confirmed_idle: request.confirmedIdle }, ctx.abort);
        }

        if (path && action !== "inventory") {
            const destination = join(backup, path.slice(5));
            await access(ctx, "read", path);
            await access(ctx, "read", destination);
            if (choice?.padding && (action === "save" || action === "restore")) {
                await access(ctx, "list", dirname(path));
                await access(ctx, "list", dirname(destination));
            }
            if (action === "save") {
                for (const name of archives) await access(ctx, "read", join(backup, name, path.slice(5)));
                await access(ctx, "edit", destination);
                await access(ctx, "edit", manifest);
            } else if (action === "restore") {
                await access(ctx, "edit", path);
            }
        }
        return run({ action, path, sha256, classification, offset, revision, keywords, legacy, archives,
            approved_keep: choice?.keep, replace: choice?.replace, approval_padding: choice?.padding }, ctx.abort);
    },
});
