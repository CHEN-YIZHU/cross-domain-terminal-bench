# Support ticket I-74

A user deleted one of two identical price fields while lint was in flight.
The editor offered to patch the survivor even when that survivor was not the flagged field.
A second report describes a shared cell linked to an additional query just before commit.
The current retry UI reports success without asking the extra query for permission.

Reproducers are in demo.py and tests/. The old adapter assumes one base, resolves by
searching the latest content and overlooks new links on retry. The host owns all
writes. It only understands the batch responses in docs/editor-protocol.md.
