## Protocol

The host starts a new process per batch. The first call gets `{"kind":"start","base":state,"events":[...],"fixes":[...]}`. Base is version 0. A fix's optional integer 'revision' (default 0 for legacy clients) is the version it inspected, between 0 and len(start.events) inclusive. Its view exists then. Version r is the state after exactly the first r events. Fixes can arrive in any order. Apply events in order. Each advances the version by one. Reply with exactly one of

- `{"kind":"reject","version":v}` for an unsafe batch.
- `{"kind":"submit","version":v,"edits":[{"file":"a.md","start":[line,col],"end":[line,col],"text":"..."}]}` for a safe batch.

The host validates the entire proposed batch against its snapshot. At most once, after a valid proposal and before any write, the editor may interpose more user events. It rejects the stale commit with zero writes and calls the same handle function with `{"kind":"stale","events":[...]}`. Re-evaluate the original diagnostics using the full history. The new state is stable. Replies must use the current version. Safe batches must succeed, unsafe ones must explicitly reject. Missing or partial results fail.

## Documents and events

Each cell ID identifies one physical SQL body. `state["files"]` maps a filename to the ordered IDs in it. `state["cells"][id]` holds a single line of prose `lead`, a space count `pad`, `eol` (LF or CRLF) and LF-normalized `body` (no CR). `workbench.render(state)` is authoritative for the raw Markdown files including prose, fences, indentation on every SQL line and file-specific cell endings. `state["views"]` maps each query name to its ordered, distinct cell IDs. A cell may be shared by many views. The original lint text is `workbench.virtual(state_at_revision, view)`, concatenating `"-- " + id + "\n" + body + "\n"` for each ID.

- `splice` replaces [start,end) in the named normalized body. Positions are zero-based [line, UTF-16 column] in the state just before that event. Inserted text may contain LF. A replacement creates new characters even when its text is identical.
- `move` removes that same cell from its old physical file and inserts it at the given zero-based index in the destination after removal. `style` changes lead, pad and eol, preserving the body.
- `view` replaces or creates one query's cell list. An empty list removes that view. `drop` removes the cell permanently and unlinks all its occurrences.

Use the field names in `workbench.apply`. Inputs are well formed. IDs and filenames are opaque. The projection changes during replay. Moves and restyling preserve identity. If after its diagnostic revision a selected view ever loses one of its required cells, its diagnostic expires even if the cell returns. For each fix, the required cells are exactly those containing its write or any of its reads. Losing a different cell from that view does not by itself invalidate the fix.

## Safety policy

Each fix gives `view`, a `write` span, a list of `reads` spans on which the diagnosis depends, and nonempty, single-line replacement `text` different from the old target. All spans are half-open UTF-8 byte offsets in that view's lint text at **that fix's revision**. A write or read must cover nonempty text on one body line, at valid character boundaries, wholly inside one cell. Reject the whole batch for invalid spans including wrappers and newline crossings. Reads may refer to other cells.

Every protected read and write must keep its original characters continuously adjacent through every user event AFTER its own revision. Any deletion, overwrite or insertion strictly inside expires the fix permanently, even if undone later. Insertions at the left or right boundary remain outside the protected text. Editing other content is allowed. Reads refer to the user-edited state immediately before the batch. Simultaneous fixes do not invalidate one another's reads.

All active views must see exactly their own requested writes, and no other changes. A write into shared text requires every current view using the cell to request that exact source span and replacement. Check agreement at proposal time on the rebased physical span, regardless of the original offsets. Every diagnostic must independently remain valid, including all reads of duplicate writes. Merge identical writes only in the output. Reject conflicting replacements or nonidentical overlapping write spans, even in a single view. Adjacent targets are distinct. One failure cancels the entire batch including unrelated files.

## Host edits

Use zero-based raw Markdown lines and UTF-16 columns, half-open, all relative to the same latest snapshot. A host edit is single-line, including replacement text. Edits must be non-overlapping with distinct starts and fully within individual authorized spans. A zero-length insertion is allowed at either edge. Apply from right to left. Equivalent decompositions are welcome. The resulting physical bytes and every expanded view must agree, including whitespace and line endings. Do not rewrite a whole document to emulate a small patch.

At most 12 files, 40 cells, 32 views, 100 events including retry, 60 fixes, 256 KiB of body text in total and 500 edits per proposal. Batches are nonempty. Input is valid Unicode, never normalize it. The original workbench.py is also available in grading. IDs never contain line breaks. Edits and replacement text contain no CR or LF. Splices may insert LF.
