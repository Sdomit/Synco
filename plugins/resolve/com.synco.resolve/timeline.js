"use strict";

class PanelError extends Error {}
const kinds = ["video", "audio"];
const fileKey = file => file.replace(/\\/g, "/").toLowerCase();

async function readTracks(timeline, visit) {
    let tracks = 0;
    for (const kind of kinds) {
        const count = await timeline.GetTrackCount(kind);
        tracks += count;
        for (let index = 1; index <= count; index++) {
            const items = await timeline.GetItemListInTrack(kind, index);
            for (const item of items || []) await visit(item, kind, index);
        }
    }
    return tracks;
}

async function source(project, mode) {
    let timeline;
    try { timeline = await project.GetCurrentTimeline(); }
    catch (_) {
        if (mode === "timeline") throw new PanelError("Resolve could not read the current timeline. Open a timeline or choose another source.");
    }
    const pool = await project.GetMediaPool();
    const paths = [], hints = {}, seen = new Set();
    let skipped = 0;
    async function collect(item, hint) {
        let file;
        try { file = item && await item.GetClipProperty("File Path"); }
        catch (_) { /* Some generators and non-file pool entries reject property queries. */ }
        if (!file) { skipped++; return; }
        const key = fileKey(file);
        if (seen.has(key)) return;
        seen.add(key);
        paths.push(file);
        if (hint) hints[file] = hint;
    }
    let empty;
    if (mode === "timeline") {
        if (!timeline) throw new PanelError("Open a timeline or choose Selected clips or Current bin.");
        // Resolve Scripting README, Timeline: track indices start at 1. Visit video first
        // so linked camera audio does not reclassify a camera file as a recorder.
        await readTracks(timeline, async (item, kind, index) => {
            let media;
            try { media = await item.GetMediaPoolItem(); } catch (_) { /* Generator or missing media. */ }
            await collect(media, (kind === "video" ? "Video " : "Audio ") + index);
        });
        empty = "The current timeline contains no file-backed audio or video clips.";
    } else if (mode === "selected") {
        let items;
        try { items = await pool.GetSelectedClips(); }
        catch (error) { if (!/no media item is selected/i.test(String(error))) throw error; }
        for (const item of items || []) await collect(item);
        empty = "Select media clips in the Media Pool or choose another source.";
    } else if (mode === "bin") {
        const bin = await pool.GetCurrentFolder();
        for (const item of (bin && await bin.GetClipList()) || []) await collect(item);
        empty = "The current bin contains no file-backed media. Open a bin containing audio or video.";
    } else throw new PanelError("Choose a source to read.");
    if (!paths.length) throw new PanelError(empty);
    return {project: await project.GetUniqueId(), original: timeline && await timeline.GetUniqueId(),
        name: timeline ? await timeline.GetName() : await project.GetName(), paths, hints,
        warnings: skipped ? ["Skipped " + skipped + " items without source media."] : []};
}

async function timelines(project, context) {
    if (await project.GetUniqueId() !== context.project) throw new PanelError("The active Resolve project changed. Read the source again.");
    const names = new Set(), ids = new Set();
    let original;
    const count = await project.GetTimelineCount();
    for (let i = 1; i <= count; i++) {
        const timeline = await project.GetTimelineByIndex(i);
        const id = await timeline.GetUniqueId();
        ids.add(id);
        names.add((await timeline.GetName()).toLowerCase());
        if (id === context.original) original = timeline;
    }
    if (context.original && !original) throw new PanelError("The original timeline is no longer in this project.");
    return {original, names, ids};
}

function available(base, names) {
    let name = base;
    for (let i = 2; names.has(name.toLowerCase()); i++) name = base + " " + i;
    return name;
}

async function restore(project, context) {
    const {original} = await timelines(project, context);
    if (!original || !await project.SetCurrentTimeline(original)) throw new PanelError("Resolve could not reopen the original timeline.");
}

async function importTimeline(project, resolve, context, result, duplicate) {
    const {original, names, ids} = await timelines(project, context);
    const base = original ? await original.GetName() : context.name;
    const name = available(base + " - Synced", names);
    const pool = await project.GetMediaPool();
    if (duplicate && original) {
        const copy = await original.DuplicateTimeline(available(base + " - Original copy", names));
        if (!copy) throw new PanelError("Resolve could not duplicate the original timeline.");
        ids.add(await copy.GetUniqueId());
    }
    const expected = new Set(result.clips.filter(c => c.start != null).map(c => fileKey(c.path)));
    for (const importSourceClips of [false, true]) {
        let timeline;
        try { timeline = await pool.ImportTimelineFromFile(result.timeline_path, {timelineName: name, importSourceClips}); }
        catch (_) { /* Resolve can reject the promise as well as return null on import failure. */ }
        if (!timeline) continue;
        if (ids.has(await timeline.GetUniqueId())) throw new PanelError("Resolve did not return a new timeline.");
        const found = new Set();
        let missing = false;
        const tracks = await readTracks(timeline, async item => {
            let path;
            try {
                const media = await item.GetMediaPoolItem();
                path = media && await media.GetClipProperty("File Path");
            } catch (_) { /* Unlinked timeline item. */ }
            if (path) found.add(fileKey(path));
            else missing = true;
        });
        if (missing || [...expected].some(key => !found.has(key))) {
            // Only discard the incomplete timeline created by this import.
            if (!await pool.DeleteTimelines([timeline])) throw new PanelError("Resolve could not remove the incomplete import. Check the Media Pool.");
            continue;
        }
        if (await timeline.GetName() !== name && !await timeline.SetName(name))
            throw new PanelError("Timeline imported, but Resolve could not assign its name. Check the Media Pool.");
        let named = true;
        for (const kind of kinds) {
            const labels = result.track_names[kind];
            for (let i = 0; i < labels.length; i++) {
                try { if (!await timeline.SetTrackName(kind, i + 1, labels[i])) named = false; }
                catch (_) { named = false; }
            }
        }
        let opened = false;
        try { opened = await project.SetCurrentTimeline(timeline) && await resolve.OpenPage("edit"); }
        catch (_) { /* The import is complete even if the page switch failed. */ }
        return "Created timeline '" + name + "' with " + found.size + " clips on " + tracks + " tracks" +
            (named ? "" : ". Some track names could not be set.") +
            (opened ? "" : ". Open the timeline from the Media Pool.");
    }
    throw new PanelError("Resolve could not import and link the synced media. Check that the source files are online.");
}

module.exports = {PanelError, source, restore, importTimeline};
