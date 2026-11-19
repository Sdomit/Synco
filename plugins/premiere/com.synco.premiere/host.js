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
                    reject(new Error((value || "Premiere did not respond").replace(/^error\n/, "")));
                else resolve(value.slice(3));
            });
        });
    }
    // Encode arguments as URI components before embedding them in ExtendScript literals.
    const argument = value => JSON.stringify(encodeURIComponent(value));
    window.synco = {name: "Premiere Pro", ...service,
        async selection() {
            const [project, ...files] = (await evaluate("SyncoPanel.selection()")).split("\n");
            return {project: decodeURIComponent(project), paths: [...new Set(files.map(decodeURIComponent))]};
        },
        openTimeline: async (project, job) => evaluate("SyncoPanel.openTimeline(" +
            argument(project) + "," + argument(await service.timeline(job)) + ")")
    };
}
