// FinHub's CodeMirror bundle.
//
// Built once with esbuild and vendored into static/vendor/, rather than
// imported from a CDN at run time. Tailwind and Chart.js do come from CDNs in
// this app, but this editor is where someone writes the code that places
// orders, and a page that cannot load its editor offline -- or that loads a
// version nobody pinned -- is a worse trade here than the extra 300 KB.
//
// Everything the page needs hangs off window.FinHubEditor. Keeping the surface
// this narrow is deliberate: app.js stays plain ES5-ish script with no module
// loader, exactly like the rest of static/.
import {EditorView, keymap, lineNumbers, highlightActiveLine,
        highlightActiveLineGutter, highlightSpecialChars, drawSelection,
        rectangularSelection, crosshairCursor, dropCursor} from "@codemirror/view";
import {EditorState, Compartment} from "@codemirror/state";
import {defaultKeymap, history, historyKeymap, indentWithTab} from "@codemirror/commands";
import {searchKeymap, highlightSelectionMatches} from "@codemirror/search";
import {python, pythonLanguage} from "@codemirror/lang-python";
import {autocompletion, completionKeymap, closeBrackets,
        closeBracketsKeymap} from "@codemirror/autocomplete";
import {syntaxHighlighting, HighlightStyle, indentOnInput,
        bracketMatching, foldGutter, foldKeymap} from "@codemirror/language";
import {tags as t} from "@lezer/highlight";
import {lintKeymap, linter, lintGutter, setDiagnostics} from "@codemirror/lint";

// The API the user may call, fetched from FinHub (which gets it from
// strategy-tool, which generates it by introspecting the authoring module).
// Stored here so the completion source can stay synchronous.
let API = [];

function iconFor(kind) {
    if (kind === "function" || kind === "method") return "function";
    if (kind === "class") return "class";
    if (kind === "namespace" || kind === "module") return "namespace";
    if (kind === "property" || kind === "field") return "property";
    return "variable";
}

/* Completion over our own API.
 *
 * Registered as an extra source on the Python language rather than as a
 * replacement, so @codemirror/lang-python's own global and local-scope
 * completion keeps working -- that is what completes the user's own
 * variables, which a static list of our names cannot. Monaco would have
 * replaced the built-in list here instead of merging with it. */
function apiCompletions(context) {
    // After a dot: only the members of that owner, so `ta.` offers the nine
    // indicators and nothing else.
    const dotted = context.matchBefore(/([A-Za-z_][\w]*)\.(\w*)$/);
    if (dotted) {
        const owner = dotted.text.split(".")[0];
        const members = API.filter(e => e.qualified.startsWith(owner + "."));
        if (!members.length) return null;
        return {
            from: dotted.from + owner.length + 1,
            options: members.map(e => ({
                label: e.name,
                type: iconFor(e.kind),
                detail: e.signature,
                info: e.doc || undefined,
            })),
            validFor: /^\w*$/,
        };
    }

    const word = context.matchBefore(/[A-Za-z_][\w]*$/);
    if (!word && !context.explicit) return null;
    const top = API.filter(e => !e.qualified.includes("."));
    return {
        from: word ? word.from : context.pos,
        options: top.map(e => ({
            label: e.name,
            type: iconFor(e.kind),
            detail: e.signature,
            info: e.doc || undefined,
        })),
        validFor: /^\w*$/,
    };
}

// Colours are CSS variables, so the page's theme (style.css) restyles the
// editor without a reconfigure. Fallbacks are CodeMirror's default light set.
const c = (name, fallback) => `var(--${name}, ${fallback})`;
const highlight = HighlightStyle.define([
    {tag: t.meta, color: c("syn-meta", "#404740")},
    {tag: t.link, textDecoration: "underline"},
    {tag: t.heading, textDecoration: "underline", fontWeight: "bold"},
    {tag: t.emphasis, fontStyle: "italic"},
    {tag: t.strong, fontWeight: "bold"},
    {tag: t.strikethrough, textDecoration: "line-through"},
    {tag: t.keyword, color: c("syn-keyword", "#708")},
    {tag: [t.atom, t.bool, t.url, t.contentSeparator, t.labelName], color: c("syn-atom", "#219")},
    {tag: [t.literal, t.inserted], color: c("syn-literal", "#164")},
    {tag: [t.string, t.deleted], color: c("syn-string", "#a11")},
    {tag: [t.regexp, t.escape, t.special(t.string)], color: c("syn-escape", "#e40")},
    {tag: t.definition(t.variableName), color: c("syn-def", "#00f")},
    {tag: t.local(t.variableName), color: c("syn-local", "#30a")},
    {tag: [t.typeName, t.namespace], color: c("syn-type", "#085")},
    {tag: t.className, color: c("syn-class", "#167")},
    {tag: [t.special(t.variableName), t.macroName], color: c("syn-special", "#256")},
    {tag: t.definition(t.propertyName), color: c("syn-prop", "#00c")},
    {tag: t.comment, color: c("syn-comment", "#940")},
    {tag: t.invalid, color: c("syn-invalid", "#f00")},
]);
const chrome = EditorView.theme({
    "&": {fontSize: "13px", height: "100%", color: c("ink", "#0f172a"),
          backgroundColor: c("panel", "#fff")},
    ".cm-scroller": {
        fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace",
        lineHeight: "1.6",
    },
    "&.cm-focused": {outline: "none"},
    ".cm-content": {caretColor: c("ink", "#0f172a")},
    ".cm-cursor, .cm-dropCursor": {borderLeftColor: c("ink", "#0f172a")},
    ".cm-gutters": {
        backgroundColor: c("cm-gutter-bg", "#f8fafc"),
        border: "none",
        color: c("cm-gutter-fg", "#94a3b8"),
    },
    ".cm-activeLine": {backgroundColor: c("cm-active", "#f8fafc")},
    ".cm-activeLineGutter": {backgroundColor: c("cm-active-gutter", "#f1f5f9")},
    ".cm-selectionBackground": {background: c("cm-selection", "#d9d9d9")},
    "&.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground":
        {background: c("cm-selection-focus", "#d7d4f0")},
    ".cm-selectionMatch": {backgroundColor: c("cm-match", "#99ff7780")},
    "&.cm-focused .cm-matchingBracket": {backgroundColor: c("cm-bracket", "#328c8252")},
    ".cm-tooltip": {backgroundColor: c("panel", "#f5f5f5"), color: c("ink", "black"),
                    border: `1px solid ${c("rule-2", "#bbb")}`},
    ".cm-panels": {backgroundColor: c("panel", "#f5f5f5"), color: c("ink", "black")},
    ".cm-textfield": {backgroundColor: c("panel", "#fff"), color: c("ink", "black"),
                      border: `1px solid ${c("rule-2", "#bbb")}`},
    ".cm-button": {backgroundImage: "none", backgroundColor: c("hover", "#eff1f5"),
                   color: c("ink", "black"), border: `1px solid ${c("rule-2", "#bbb")}`},
});

const readOnly = new Compartment();

function create(parent, doc, onChange) {
    const view = new EditorView({
        parent,
        state: EditorState.create({
            doc: doc || "",
            extensions: [
                lineNumbers(),
                highlightActiveLineGutter(),
                highlightSpecialChars(),
                history(),
                foldGutter(),
                drawSelection(),
                dropCursor(),
                EditorState.allowMultipleSelections.of(true),
                indentOnInput(),
                syntaxHighlighting(highlight),
                bracketMatching(),
                closeBrackets(),
                autocompletion(),
                rectangularSelection(),
                crosshairCursor(),
                highlightActiveLine(),
                highlightSelectionMatches(),
                lintGutter(),
                keymap.of([
                    ...closeBracketsKeymap,
                    ...defaultKeymap,
                    ...searchKeymap,
                    ...historyKeymap,
                    ...foldKeymap,
                    ...completionKeymap,
                    ...lintKeymap,
                    indentWithTab,
                ]),
                python(),
                // Our names, merged with the language's own sources.
                pythonLanguage.data.of({autocomplete: apiCompletions}),
                readOnly.of(EditorState.readOnly.of(false)),
                EditorView.updateListener.of(update => {
                    if (update.docChanged && onChange) onChange();
                }),
                chrome,
            ],
        }),
    });
    return view;
}

function getValue(view) {
    return view.state.doc.toString();
}

function setValue(view, text) {
    view.dispatch({
        changes: {from: 0, to: view.state.doc.length, insert: text || ""},
    });
}

/* Server-side diagnostics, placed on the right lines.
 *
 * `line` and `offset` come from strategy-tool as 1-based, which is how Python
 * reports them; CodeMirror wants document offsets. A line number past the end
 * of the document is clamped rather than dropped -- it happens when the user
 * edits after a check was requested, and losing the message would be worse
 * than showing it on the last line. */
function showDiagnostics(view, diagnostics) {
    const doc = view.state.doc;
    const marks = (diagnostics || []).map(d => {
        const lineNo = Math.max(1, Math.min(doc.lines, d.line || 1));
        const line = doc.line(lineNo);
        const from = Math.min(line.to, line.from + Math.max(0, (d.offset || 1) - 1));
        return {
            from,
            to: line.to > from ? line.to : from + 1,
            severity: d.severity === "warning" ? "warning" : "error",
            message: d.message,
        };
    });
    view.dispatch(setDiagnostics(view.state, marks));
}

function setApi(entries) {
    API = Array.isArray(entries) ? entries : [];
}

function setReadOnly(view, flag) {
    view.dispatch({
        effects: readOnly.reconfigure(EditorState.readOnly.of(!!flag)),
    });
}

window.FinHubEditor = {
    create, getValue, setValue, showDiagnostics, setApi, setReadOnly,
};
