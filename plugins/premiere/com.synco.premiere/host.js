"use strict";
if (window.cep_node) {
    const requireNode = window.cep_node.require;
    const file = requireNode("url").fileURLToPath(location.href);
    const path = requireNode("path");
    const service = requireNode(path.join(path.dirname(file), "service.js"));
    function evaluate(script) {
        return new Promise((resolve, reject) => {
            window.__adobe_cep__.evalScript(script, value => {
                if (typeof value !== "string" || !value.startsWith("ok\n"))
                    reject(new Error(typeof value === "string" && value.startsWith("error\n") ?
                        value.slice(6) : "Premiere did not respond. Reopen the panel and try again."));
                else resolve(value.slice(3));
            });
        });
    }
    // Encode arguments as URI components before embedding them in ExtendScript literals.
    const argument = value => JSON.stringify(encodeURIComponent(value));
    window.synco = {name: "Premiere Pro", ...service,
        openExternal(url) {
            if (window.cep.util.openURLInDefaultBrowser(url) !== 0)
                throw new Error("Premiere could not open the link in your browser.");
        },
        async selection(mode) {
            const [project, name, skipped, ...rows] = (await evaluate("SyncoPanel.selection(" + argument(mode) + ")")).split("\n");
            const paths = [], hints = {};
            for (const row of rows) {
                const [path, hint] = row.split("\t").map(decodeURIComponent);
                paths.push(path);
                if (hint) hints[path] = hint;
            }
            return {project: decodeURIComponent(project), name: decodeURIComponent(name), paths, hints,
                warnings: Number(skipped) ? ["Skipped " + skipped + " offline or unavailable items."] : []};
        },
        openTimeline: async (context, job) => evaluate("SyncoPanel.openTimeline(" +
            argument(context.project) + "," + argument(await service.timeline(job)) + "," + argument(context.name) + ")")
    };
}
