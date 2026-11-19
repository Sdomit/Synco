// ExtendScript uses ES3. Each field is URI-encoded before crossing evalScript.
var SyncoPanel = {
    walkTracks: function (sequence, visit) {
        var lists = [sequence.videoTracks, sequence.audioTracks], k, t, c, clips;
        for (k = 0; k < lists.length; k++) {
            for (t = 0; t < lists[k].numTracks; t++) {
                clips = lists[k][t].clips;
                for (c = 0; c < clips.numItems; c++)
                    visit(clips[c].projectItem, (k === 0 ? "Video " : "Audio ") + (t + 1));
            }
        }
    },

    selection: function (mode) {
        try {
            var p = app.project;
            if (!p || !p.rootItem) return "error\nOpen a Premiere project first.";
            var seq = p.activeSequence, seen = {}, files = [], skipped = 0, empty;
            function collect(item, hint) {
                if (!item) { skipped++; return; }
                if (item.type === ProjectItemType.BIN || item.isSequence()) return;
                var path = item.isOffline() ? "" : item.getMediaPath();
                if (!path) { skipped++; return; }
                var key = "$" + path.replace(/\\/g, "/").toLowerCase();
                if (!seen[key]) {
                    seen[key] = true;
                    files.push(encodeURIComponent(path) + "\t" + encodeURIComponent(hint || ""));
                }
            }
            function collectBin(bin) {
                for (var i = 0; i < bin.children.numItems; i++) {
                    var item = bin.children[i];
                    if (item.type === ProjectItemType.BIN) collectBin(item);
                    else collect(item);
                }
            }
            if (mode === "timeline") {
                if (!seq) return "error\nOpen a sequence or choose Selected clips or Current bin.";
                SyncoPanel.walkTracks(seq, collect);
                empty = "The active sequence contains no file-backed audio or video clips.";
            } else if (mode === "selected") {
                // Adobe-CEP/Samples, PProPanel/jsx/PPRO/Premiere.jsx (setOffline):
                // a Project view can belong to another open project.
                var views = app.getProjectViewIDs() || [];
                for (var v = 0; v < views.length; v++) {
                    var owner = app.getProjectFromViewID(views[v]);
                    if (!owner || owner.documentID !== p.documentID) continue;
                    var items = app.getProjectViewSelection(views[v]) || [];
                    for (var j = 0; j < items.length; j++) {
                        if (items[j].type === ProjectItemType.BIN) collectBin(items[j]);
                        else collect(items[j]);
                    }
                }
                empty = "Select media clips in the Project panel or choose another source.";
            } else if (mode === "bin") {
                var bin = p.getInsertionBin();
                if (bin) collectBin(bin);
                empty = "The current bin contains no file-backed media.";
            } else return "error\nChoose a source to read.";
            if (!files.length) return "error\n" + (skipped ? "No online media in this source. Relink offline clips and try again." : empty);
            return "ok\n" + [encodeURIComponent(p.documentID), encodeURIComponent(seq ? seq.name : p.name),
                skipped].concat(files).join("\n");
        } catch (e) { return "error\nPremiere could not read this source. Check the project and try again."; }
    },

    openTimeline: function (id, path, base) {
        try {
            var p = app.project;
            if (!p || !p.rootItem || p.documentID !== decodeURIComponent(id))
                return "error\nThe active Premiere project changed. Read the source again.";
            var before = {}, names = {}, i, seq;
            for (i = 0; i < p.sequences.numSequences; i++) {
                seq = p.sequences[i];
                before["$" + seq.sequenceID] = true;
                names["$" + seq.name.toLowerCase()] = true;
            }
            base = decodeURIComponent(base) + " - Synced";
            var name = base;
            for (i = 2; names["$" + name.toLowerCase()]; i++) name = base + " " + i;
            var bin, children = p.rootItem.children;
            for (i = 0; i < children.numItems; i++)
                if (children[i].type === ProjectItemType.BIN && children[i].name === "Synco") { bin = children[i]; break; }
            if (!bin) bin = p.rootItem.createBin("Synco");
            if (!bin || !p.importFiles([decodeURIComponent(path)], true, bin, false))
                return "error\nPremiere could not import the XML into the Synco bin.";
            for (i = 0; i < p.sequences.numSequences; i++) {
                seq = p.sequences[i];
                if (before["$" + seq.sequenceID]) continue;
                seq.name = name;
                var inBin = false;
                for (var j = 0; j < bin.children.numItems; j++)
                    if (bin.children[j].nodeId === seq.projectItem.nodeId) inBin = true;
                if (!inBin && seq.projectItem.moveBin(bin) !== 0)
                    return "error\nSequence imported, but Premiere could not move it into the Synco bin.";
                p.openSequence(seq.sequenceID);
                var paths = {}, clips = 0;
                SyncoPanel.walkTracks(seq, function (item) {
                    if (!item) return;
                    var key = "$" + item.nodeId;
                    if (!paths[key]) { paths[key] = true; clips++; }
                });
                var tracks = seq.videoTracks.numTracks + seq.audioTracks.numTracks;
                var opened = p.activeSequence && p.activeSequence.sequenceID === seq.sequenceID;
                return "ok\nCreated sequence '" + seq.name + "' with " + clips + " clips on " + tracks +
                    " tracks" + (opened ? "" : ". Open it from the Synco bin.");
            }
            return "error\nXML imported. Check the Synco bin for the new sequence.";
        } catch (e) { return "error\nPremiere could not finish the import. Check the Synco bin."; }
    }
};
