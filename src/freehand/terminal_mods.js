import { Console } from "node:console";
import { existsSync, readFileSync, realpathSync, statSync } from "node:fs";
import { dirname, isAbsolute, join, relative, resolve, sep } from "node:path";
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";

// Reserve stdout for frames, including while evaluating trusted modules.
const send = process.stdout.write.bind(process.stdout);
globalThis.console = new Console(process.stderr);
process.stdout.write = process.stderr.write.bind(process.stderr);

function inside(root, path) {
    const file = realpathSync(path);
    const name = relative(root, file);
    if (isAbsolute(name) || name === ".." || name.startsWith(`..${sep}`)) {
        throw new Error("Mod path outside plugin directory");
    }
    return file;
}

function entry(path) {
    if (!isAbsolute(path)) {
        throw new Error("Expected an absolute mod path");
    }
    const root = realpathSync(path);
    if (statSync(root).isFile()) {
        return { file: root, options: {} };
    }
    const hooks = inside(root, join(root, "hooks", "hooks.json"));
    const { modules } = JSON.parse(readFileSync(hooks, "utf8"));
    if (!Array.isArray(modules) || modules.length !== 1 || isAbsolute(modules[0])) {
        throw new Error("Expected one relative hooks module");
    }
    const file = inside(root, resolve(dirname(hooks), modules[0]));
    const manifest = join(root, ".claude-plugin", "plugin.json");
    const options = {};
    if (existsSync(manifest)) {
        const { userConfig = {} } = JSON.parse(readFileSync(inside(root, manifest), "utf8"));
        for (const [key, field] of Object.entries(userConfig)) {
            if (Object.hasOwn(field, "default")) {
                options[key] = field.default;
            }
        }
    }
    return { file, options };
}

async function load(path) {
    const { file, options } = entry(path);
    const { register } = await import(pathToFileURL(file).href);
    const hooks = [];
    await register((name, matcher, handler) => {
        if (typeof matcher === "function") {
            hooks.push({ name, matcher: {}, handler: matcher });
        } else {
            hooks.push({ name, matcher, handler });
        }
    }, options);
    return hooks;
}

function matches(expected, value) {
    if (Array.isArray(expected)) {
        return expected.includes(value);
    }
    if (expected instanceof RegExp) {
        expected.lastIndex = 0;
        return typeof value === "string" && expected.test(value);
    }
    return expected === value;
}

function text(children, separator) {
    return [children].flat().filter(child =>
        typeof child === "string" || typeof child === "number"
    ).join(separator);
}

const api = {
    command: { register: async () => {} },
    ui: {
        invalidate() {},
        resolve: () => ({
            Box: ({ children, flexDirection, gap = 0 }) =>
                text(children, flexDirection === "column" ? "\n" : " ".repeat(gap)),
            Text: ({ children }) => text(children, ""),
        }),
    },
};

async function dispatch(hooks, name, event, finish, index = 0) {
    for (let i = index; i < hooks.length; i++) {
        const hook = hooks[i];
        if (hook.name !== name) {
            continue;
        }
        let downstream;
        const next = (input = event) => downstream ??= dispatch(hooks, name, input, finish, i + 1);
        try {
            if (!Object.entries(hook.matcher).every(([key, value]) => matches(value, event[key]))) {
                continue;
            }
            return await hook.handler(api, event, next);
        } catch {
            // A hook can fail after awaiting next. Never replay the downstream hooks.
            return next();
        }
    }
    return finish(event);
}

function plain(value) {
    if (typeof value !== "string") {
        return "";
    }
    return Bun.stripANSI(value).replace(/(?!\n)\p{Cc}/gu, "");
}

const plugins = [];
for (const path of process.argv.slice(2)) {
    try {
        plugins.push(await load(path));
    } catch {
        // A broken module must not prevent the remaining mods from registering.
    }
}

let session;
let calls = 0;
async function render({ columns, busy, session: id, toolCalls }) {
    if (!Number.isSafeInteger(toolCalls) || toolCalls < 0 || typeof id !== "string") {
        throw new Error("Invalid mod frame");
    }
    const starting = session !== id;
    const event = (component, props) => ({
        component, props, surface: "terminal", requestId: component, viewport: { columns, isFullscreen: true },
    });
    const above = [];
    const beside = [];
    for (const hooks of plugins) {
        if (starting) {
            const start = { cwd: process.env.FREEHAND_MOD_CWD || process.cwd(), surface: "terminal", isInteractive: true };
            await dispatch(hooks, "session.start", start, ({ cwd }) => ({ cwd }));
        }
        for (let i = starting ? 0 : calls; i < toolCalls; i++) {
            await dispatch(hooks, "tool.call", { tool: "", input: {} }, () => ({}));
        }
        const band = event("AbovePrompt", { bodyColumns: columns, isWorking: busy, isCollapsed: false, view: {} });
        const maxColumns = columns >= 48 ? Math.floor(columns / 3) : 0;
        const cell = event("BesidePrompt", { maxColumns, isWorking: busy, view: {} });
        const rows = plain(await dispatch(hooks, "ui.render", band, () => ""));
        const status = plain(await dispatch(hooks, "ui.render", cell, () => ""));
        if (rows) {
            above.push(...rows.split("\n"));
        }
        if (status) {
            beside.push(status.replaceAll("\n", " "));
        }
    }
    session = id;
    calls = toolCalls;
    const spinner = event("Spinner", { word: "Thinking", message: null, suffix: "", mode: "thinking" });
    const suffix = busy ? await dispatch(plugins.flat(), "ui.render", spinner, e => e.props?.suffix) : "";
    return { above, beside: beside.join(" "), spinner: plain(suffix).replaceAll("\n", " ") };
}

for await (const line of createInterface({ input: process.stdin, crlfDelay: Infinity })) {
    let frame;
    try {
        frame = await render(JSON.parse(line));
    } catch {
        frame = { above: [], beside: "", spinner: "" };
    }
    send(`${JSON.stringify(frame)}\n`);
}
