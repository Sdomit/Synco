// ExtendScript runs in the Premiere project context. Use ES3 and native URI encoding.
var SyncoPanel = {
    selection: function () {
        try {
            var project = app.project;
            var ids = app.getProjectViewIDs();
            var result = [encodeURIComponent(project.documentID)];
            function collect(item) {
                if (item.type === ProjectItemType.BIN) {
                    for (var i = 0; i < item.children.numItems; i++) collect(item.children[i]);
                } else if (!item.isSequence()) {
                    var file = item.getMediaPath();
                    if (file) result.push(encodeURIComponent(file));
                }
            }
            for (var v = 0; v < ids.length; v++) {
                var owner = app.getProjectFromViewID(ids[v]);
                if (!owner || owner.documentID !== project.documentID) continue;
                var items = app.getProjectViewSelection(ids[v]);
                for (var j = 0; j < items.length; j++) collect(items[j]);
            }
            return "ok\n" + result.join("\n");
        } catch (e) { return "error\n" + e.toString(); }
    },
    openTimeline: function (id, path) {
        try {
            var p = app.project;
            if (p.documentID !== decodeURIComponent(id)) return "error\nThe active Premiere project changed.";
            var before = {}, i;
            for (i = 0; i < p.sequences.numSequences; i++) before[p.sequences[i].sequenceID] = true;
            if (!p.importFiles([decodeURIComponent(path)], true, p.getInsertionBin(), false))
                return "error\nPremiere could not import the XML.";
            for (i = 0; i < p.sequences.numSequences; i++) {
                var seq = p.sequences[i];
                if (!before[seq.sequenceID] && p.openSequence(seq.sequenceID)) return "ok\n";
            }
            return "error\nXML imported. Open the new sequence from the Project panel.";
        } catch (e) { return "error\n" + e.toString(); }
    }
};
