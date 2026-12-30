#!/usr/bin/env python3
"""PreToolUse guard for Bash and Playwright MCP calls.

settings.json stays the only policy list. Its Bash(...) deny and ask rules match
the command as written, so this hook re-applies them to forms they miss: absolute
paths, wrappers (guard-run, env, xargs, bash -c, ssh ...), and global git or
systemctl options. It adds the checks that a rule cannot express: guard-run for
heavy jobs, download-to-shell pipelines, credential paths, scripts and just recipes
that reach a checkpoint, and loopback-only browsing.

This is a guardrail, not a sandbox. Register it with "onFailure": "block".
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
INTERPRETERS = SHELLS | {"python", "python3", "node", "perl", "ruby"}
PRIVILEGED = {"sudo", "sudoedit", "doas", "su", "pkexec", "run0"}
RESERVED = {"if", "then", "elif", "else", "while", "until", "do", "!", "{", "}"}
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
CREDENTIALS = re.compile(
    r"(?:^|[/=:@])(?:\.ssh|\.gnupg|\.aws|\.azure|\.config/(?:gcloud|gh|mcp-secrets)"
    r"|\.local/share/opencode|\.claude/\.credentials\.json)(?:/|$)"
)
# Wrapper: (options that take a separate value, positionals before the command)
WRAPPERS = {
    "timeout": ({"-s", "--signal", "-k", "--kill-after"}, 1),
    "nice": ({"-n", "--adjustment"}, 0),
    "ionice": ({"-c", "--class", "-n", "--classdata"}, 0),
    "env": ({"-u", "--unset", "-C", "--chdir"}, 0),
    "xargs": ({"-I", "-n", "-P", "-d", "-L", "-s", "-a", "-E"}, 0),
    "exec": ({"-a"}, 0),
    "stdbuf": ({"-i", "-o", "-e"}, 0),
    "time": ({"-f", "-o"}, 0),
    "watch": ({"-n", "--interval"}, 0),
    "strace": ({"-o", "-e", "-s"}, 0),
    "systemd-run": ({"-p", "--property", "-u", "--unit", "-E", "--setenv"}, 0),
    "taskset": (set(), 1),
    "chrt": (set(), 1),
    "flock": ({"-w", "--timeout"}, 1),
    "nohup": (set(), 0),
    "setsid": (set(), 0),
    "command": (set(), 0),
    "builtin": (set(), 0),
    "systemd-inhibit": (set(), 0),
}
GUARD_FORM = (
    "guard-run -- timeout --signal=TERM --kill-after=10s 120s <command> <arguments...>"
)
JUST_WITH_VALUE = {"-f", "--justfile", "-d", "--working-directory"}


class Command:
    def __init__(self):
        self.words = []
        self.redirects = []
        self.stdin = ""


class Parser:
    """Split shell text into pipelines, including nested substitutions."""

    def __init__(self, text):
        self.text = text
        self.at = 0
        self.pipelines = []
        self.heredocs = []
        self.broken = False
        self.parse(None)

    def peek(self, size=1):
        return self.text[self.at : self.at + size]

    def quoted(self, closing):
        """Read double-quoted text (or a heredoc body when closing is None)."""
        out = []
        while self.at < len(self.text):
            char = self.peek()
            if char == closing:
                self.at += 1
                return "".join(out)
            if char == "\\":
                out.append(self.text[self.at + 1 : self.at + 2])
                self.at += 2
            elif char == "`" or self.peek(2) == "$(":
                out.append(self.substitution())
            else:
                out.append(char)
                self.at += 1
        self.broken = self.broken or closing is not None
        return "".join(out)

    def substitution(self):
        start = self.at
        if self.peek() == "`":
            self.at += 1
            self.parse("`")
        elif self.peek(3) == "$((":
            depth = 0
            while self.at < len(self.text):
                depth += {"(": 1, ")": -1}.get(self.peek(), 0)
                self.at += 1
                if depth == 0 and self.text[self.at - 1] == ")":
                    break
            inner = self.text[start + 3 : self.at]
            if "$(" in inner or "`" in inner:
                self.pipelines += Parser(inner).pipelines
        else:
            self.at += 2
            self.parse(")")
        return self.text[start : self.at]

    def read_heredocs(self):
        for command, delimiter, literal in self.heredocs:
            body = []
            while self.at < len(self.text):
                end = self.text.find("\n", self.at)
                end = len(self.text) if end < 0 else end
                line = self.text[self.at : end]
                self.at = end + 1
                if line.lstrip("\t") == delimiter:
                    break
                body.append(line)
            command.stdin += "\n".join(body)
            if not literal:
                nested = Parser("")
                nested.text = command.stdin
                nested.quoted(None)
                self.pipelines += nested.pipelines
        self.heredocs = []

    def parse(self, closing):
        pipeline, command, word = [], Command(), None
        redirect, cases = None, 0

        def end_word():
            nonlocal word, redirect
            if word is None:
                return
            if redirect == "<<<":
                command.stdin += word
            elif redirect in ("<<", "<<-"):
                self.heredocs.append((command, word, literal))
            elif redirect:
                command.redirects.append(word)
            else:
                command.words.append(word)
            word, redirect = None, None

        def end_command(piped=False):
            nonlocal pipeline, command, cases
            end_word()
            if command.words or command.redirects or command.stdin:
                cases += command.words[:1] == ["case"]
                cases -= command.words[:1] == ["esac"]
                pipeline.append(command)
            command = Command()
            if not piped and pipeline:
                self.pipelines.append(pipeline)
                pipeline = []

        literal = False
        while self.at < len(self.text):
            char = self.peek()
            if char == ")" and [*command.words, word][0] == "esac":
                end_command()
            if char == closing and not (
                char == ")" and (cases > 0 or command.words[:1] == ["case"])
            ):
                self.at += 1
                end_command()
                return
            if char == "\\":
                if self.peek(2) != "\\\n":
                    word = (word or "") + self.text[self.at + 1 : self.at + 2]
                    literal = True
                self.at += 2
            elif char == "'" or self.peek(2) == "$'":
                ansi = char == "$"
                self.at += 1 + ansi
                word, literal = word or "", True
                while self.at < len(self.text) and self.peek() != "'":
                    self.at += ansi and self.peek() == "\\"
                    word += self.peek()
                    self.at += 1
                self.broken = self.broken or self.at >= len(self.text)
                self.at += 1
            elif char == '"':
                self.at += 1
                literal = True
                word = (word or "") + self.quoted('"')
            elif char == "`" or self.peek(2) == "$(":
                word = (word or "") + self.substitution()
            elif self.peek(2) in ("<(", ">("):
                start = self.at
                self.at += 2
                self.parse(")")
                word = (word or "") + self.text[start : self.at]
            elif char == "#" and word is None:
                end = self.text.find("\n", self.at)
                self.at = len(self.text) if end < 0 else end
            elif char == "\n":
                end_command()
                self.at += 1
                self.read_heredocs()
            elif char in " \t\r":
                end_word()
                self.at += 1
            elif char in "<>" or self.peek(2) == "&>":
                if word is not None and word.isdigit():
                    word = None
                end_word()
                redirect = re.match(r"&>>?|<<<|<<-?|[<>][<>&|]?", self.text[self.at :])
                redirect = redirect.group()
                self.at += len(redirect)
                literal = False
            elif char == "|" and self.peek(2) != "||":
                self.at += 2 if self.peek(2) == "|&" else 1
                end_command(piped=True)
            elif char in ";&|":
                self.at += 2 if self.peek(2) in ("&&", "||", ";;") else 1
                end_command()
            elif char == "(":
                end_command()
                self.at += 1
                self.parse(")")
            elif char == ")":
                end_command()
                self.at += 1
            else:
                word = (word or "") + char
                self.at += 1
        self.broken = self.broken or closing is not None
        end_command()


def skip_options(words, with_value):
    while words and words[0].startswith("-") and words[0] != "-":
        option = words.pop(0)
        if option == "--":
            break
        if option in with_value and words:
            words.pop(0)
    return words


def strip_prefix(words):
    words = list(words)
    while words and (words[0] in RESERVED or ASSIGNMENT.match(words[0])):
        words.pop(0)
    return words


def normalize(words):
    """Reduce a command to the form that the settings rules describe."""
    name = os.path.basename(words[0])
    rest = words[1:]
    if name == "git":
        rest = skip_options(
            list(rest), {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
        )
    elif name == "systemctl":
        rest = [word for word in rest if not word.startswith("-")]
    return [name, *rest]


def expand(command, chain=()):
    """Yield (wrapper chain, words) for a command and everything it runs."""
    words = strip_prefix(command.words)
    if not words:
        return
    name = os.path.basename(words[0])
    yield chain, normalize(words)
    inner = list(words[1:])
    nested = chain + (name,)

    if name == "guard-run":
        inner = inner[inner.index("--") + 1 :] if "--" in inner else []
    elif name in WRAPPERS:
        if name == "command" and inner[:1] and inner[0] in ("-v", "-V"):
            return
        if name == "env" and inner[:1] and inner[0] in ("-S", "--split-string"):
            yield from expand_text(" ".join(inner[1:]), nested)
            return
        with_value, positionals = WRAPPERS[name]
        inner = skip_options(inner, with_value)[positionals:]
    elif name in SHELLS:
        for index, word in enumerate(inner):
            if re.fullmatch(r"-[a-z]*c[a-z]*", word):
                yield from expand_text(" ".join(inner[index + 1 : index + 2]), nested)
                break
        yield from expand_text(command.stdin, nested)
        return
    elif name == "eval":
        yield from expand_text(" ".join(inner), nested)
        return
    elif name == "ssh":
        remote = skip_options(
            inner,
            {"-i", "-p", "-l", "-o", "-F", "-J", "-L", "-R", "-D", "-b", "-c"},
        )
        yield from expand_text(" ".join(remote[1:]), nested)
        return
    elif name == "find":
        for index, word in enumerate(inner):
            if word in ("-exec", "-execdir", "-ok", "-okdir"):
                child = Command()
                child.words = inner[index + 1 :]
                yield from expand(child, nested)
        return
    else:
        return
    child = Command()
    child.words, child.stdin = inner, command.stdin
    yield from expand(child, nested)


def expand_text(text, chain):
    for pipeline in Parser(text).pipelines:
        for command in pipeline:
            yield from expand(command, chain)


def load_rules(kind):
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    rules = json.loads((root / "settings.json").read_text())["permissions"][kind]
    compiled = []
    for rule in rules:
        if rule.startswith("Bash(") and rule.endswith(")"):
            body = rule[5:-1]
            if body.endswith(" *") and body.count("*") == 1:
                pattern = re.escape(body[:-2]) + r"(?: .*)?"
            else:
                pattern = ".*".join(map(re.escape, body.split("*")))
            compiled.append((rule, re.compile(pattern, re.DOTALL)))
    if not compiled:
        raise ValueError(f"no Bash {kind} rules in settings.json")
    return compiled


def is_heavy(words):
    name, rest = words[0], words[1:]
    if {"--help", "-h", "--version", "-V", "help"} & set(rest):
        return False
    plain = [word for word in rest if not word.startswith(("-", "+"))]
    first = plain[0] if plain else ""
    if name == "cargo":
        return first in {
            "b",
            "build",
            "c",
            "check",
            "clippy",
            "d",
            "doc",
            "t",
            "test",
            "bench",
            "r",
            "run",
            "rustc",
            "install",
            "nextest",
        }
    if name in ("make", "gmake", "ninja"):
        return not {"-n", "--dry-run", "--just-print"} & set(rest)
    if name in ("npm", "pnpm", "yarn", "bun"):
        script = plain[1] if first == "run" and len(plain) > 1 else first
        return bool(re.match(r"(build|test)\b", script))
    if name == "pytest":
        return any(re.match(r"-n|--numprocesses", word) for word in rest)
    if name == "cmake":
        return "--build" in rest
    if name in ("docker", "podman"):
        return first == "build" or plain[:2] == ["compose", "build"]
    return name in ("makepkg", "ffmpeg", "jest", "vitest") or (name, first) in {
        ("dx", "build"),
        ("dx", "bundle"),
        ("dx", "check"),
        ("go", "build"),
        ("go", "install"),
        ("go", "test"),
        ("go", "vet"),
        ("meson", "compile"),
        ("meson", "test"),
        ("graphify", "extract"),
    }


def is_guarded(chain):
    # The timeout must be inside guard-run: killing the client alone can leave the
    # systemd service running.
    return "guard-run" in chain and "timeout" in chain[chain.index("guard-run") :]


def script_source(words, cwd):
    """Return (path, text) if this runs a local shell script."""
    if words[0] in SHELLS:
        operands = skip_options(list(words[1:]), {"-o", "-O"})
        if any(re.fullmatch(r"-[a-z]*c[a-z]*", word) for word in words[1:]):
            return None
        target = operands[0] if operands else None
    else:
        target = words[0] if "/" in words[0] else None
    if not target:
        return None
    path = Path(cwd, os.path.expandvars(os.path.expanduser(target)))
    if not path.is_file() or path.stat().st_size > 1 << 20:
        return None
    source = path.read_bytes()
    if words[0] not in SHELLS and not re.match(rb"#!.*sh\b", source):
        return None
    return target, source.decode(errors="replace")


def requested_recipes(names, recipes, aliases):
    """Split just arguments into recipe names, skipping each recipe's parameters."""
    found, rest = [], list(names)
    while rest:
        name = aliases.get(rest[0], rest[0])
        found.append(name)
        del rest[0]
        for parameter in recipes.get(name, {}).get("parameters", []):
            del rest[: 1 if parameter["kind"] == "singular" else len(rest)]
    return found


def recipe_source(words, cwd):
    """Return the body of the requested just recipes and everything they call.

    Uses the static JSON dump, so nothing in the justfile runs. Returns None when
    just only prints information, or cannot load a justfile and so runs nothing.
    """
    options, names, rest = [], [], list(words[1:])
    while rest:
        word = rest.pop(0)
        if word in JUST_WITH_VALUE and rest:
            options += [word, rest.pop(0)]
        elif word == "--set":
            del rest[:2]
        elif word.startswith(("--justfile=", "--working-directory=")):
            options.append(word)
        elif not word.startswith("-"):
            names.append(word)
        elif word not in ("--yes", "--quiet", "-q", "--verbose", "-v", "--no-deps"):
            # Listing, dumping, formatting, or help. --command and --choose can run
            # anything, so report them as unknown.
            return "" if word in ("-c", "--command", "--choose") else None
    dump = subprocess.run(
        ["just", *options, "--dump", "--dump-format", "json"],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=3,
        check=False,
    )
    if dump.returncode:
        return None
    justfile = json.loads(dump.stdout)
    recipes = justfile["recipes"]
    aliases = {name: alias["target"] for name, alias in justfile["aliases"].items()}
    pending = requested_recipes(names or [justfile["first"]], recipes, aliases)
    seen, bodies = set(), []
    while pending:
        name = pending.pop()
        if name in seen or not name:
            continue
        seen.add(name)
        if "::" in name:
            return ""
        if name not in recipes:
            continue  # just itself rejects an unknown recipe.
        recipe = recipes[name]
        pending += [dependency["recipe"] for dependency in recipe["dependencies"]]
        body = "\n".join(
            "".join(part if isinstance(part, str) else "VALUE" for part in line)
            for line in recipe["body"]
        )
        body = re.sub(r"(?m)^\s*[@-]+", "", body)
        bodies.append(body)
        for _, inner in expand_text(body, ()):
            if inner[0] == "just":
                called = [word for word in inner[1:] if not word.startswith("-")]
                pending += requested_recipes(called, recipes, aliases)
    return "\n".join(bodies)


def checkpoint_inside(text, ask):
    """Find the first escalation or ask rule in the text of a script or recipe."""
    escalates, question = None, None
    for _, words in expand_text(text, ()):
        line = " ".join(words)
        if words[0] in PRIVILEGED:
            escalates = words[0]
        for rule, pattern in ask:
            if pattern.fullmatch(line):
                question = question or rule
    return escalates, question


def check_bash(command, cwd):
    parser = Parser(command)
    if parser.broken:
        return "deny", "Unbalanced quoting. Rewrite the command more simply."
    deny, ask = load_rules("deny"), load_rules("ask")
    question = None

    for pipeline in parser.pipelines:
        downloaded = False
        for item in pipeline:
            for word in item.words + item.redirects:
                if not re.search(r"\s", word) and CREDENTIALS.search(word):
                    return "deny", "Credential directories are off limits."
            expanded = list(expand(item))
            names = {words[0] for _, words in expanded}
            text = " ".join(item.words)
            fetches = re.search(r"(?:\$\(|`|<\()\s*(?:curl|wget)\b", text)
            if names & INTERPRETERS and (downloaded or fetches):
                return "deny", "Do not pipe a download into an interpreter."
            downloaded = downloaded or bool(names & {"curl", "wget"})

            # The script path is lost by normalize(), so check the raw words too.
            raw = strip_prefix(item.words)
            for words in [words for _, words in expanded] + ([raw] if raw else []):
                script = script_source(words, cwd)
                if script:
                    escalates, rule = checkpoint_inside(script[1], ask)
                    if escalates:
                        return "deny", (
                            f"{script[0]} invokes {escalates}. Give the user the exact "
                            "command to run instead."
                        )
                    if rule:
                        question = question or f"{script[0]} contains {rule}."

            for chain, words in expanded:
                line = " ".join(words)
                for rule, pattern in deny:
                    if pattern.fullmatch(line):
                        return "deny", (
                            f"Blocked by {rule}. Do not work around it; if the user "
                            "needs this, give them the exact command to run."
                        )
                if is_heavy(words) and not is_guarded(chain):
                    return "deny", (
                        f"'{words[0]}' is a heavy job. Run it as: {GUARD_FORM}"
                    )
                for rule, pattern in ask:
                    if pattern.fullmatch(line):
                        question = question or f"Matches {rule}."
                if words[0] == "just":
                    source = recipe_source(words, cwd)
                    if source == "":
                        question = question or "Cannot tell what this just call runs."
                    elif source:
                        escalates, rule = checkpoint_inside(source, ask)
                        if escalates or rule:
                            question = question or (
                                f"The just recipe contains {escalates or rule}."
                            )
                if words[0] == "cd" and len(words) == 2:
                    target = os.path.expandvars(os.path.expanduser(words[1]))
                    if Path(cwd, target).is_dir():
                        cwd = str(Path(cwd, target))
    return ("ask", question) if question else (None, None)


def check_playwright(tool_input):
    if "filename" in tool_input:
        return (
            "deny",
            "Artifact filenames are disabled; use the fixed output directory.",
        )
    if "url" in tool_input:
        url = urlsplit(str(tool_input["url"]))
        if (
            url.scheme not in ("http", "https")
            or url.hostname not in ("localhost", "127.0.0.1")
            or url.username
            or url.password
        ):
            return "deny", "Browsing is limited to localhost and 127.0.0.1."
    return None, None


def main():
    event = json.load(sys.stdin)
    if event["tool_name"] == "Bash":
        decision, reason = check_bash(event["tool_input"]["command"], event["cwd"])
    elif event["tool_name"].startswith("mcp__playwright__"):
        decision, reason = check_playwright(event["tool_input"])
    else:
        raise ValueError("unexpected tool")
    if decision:
        output = {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
            "permissionDecisionReason": f"command-guard: {reason}",
        }
        print(json.dumps({"hookSpecificOutput": output}))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:  # noqa: BLE001
        # Exit 2 blocks the call; onFailure covers crashes before this point.
        print(f"command-guard failed: {type(error).__name__}: {error}", file=sys.stderr)
        sys.exit(2)
