# The question history is recorded by default, in one SQLite file

Every `ask` and its answer is stored on the operator's machine until they delete it, so that
a decision can be found again whichever agent asked for it. The operator reads it with
`text-wall-breaker history`; no MCP tool returns it, since an answer given to one agent in
one project is not meant for the next.

It is on by default, because a history that has to be switched on first is empty when it is
needed. The file is private to the user but not encrypted, as are the agent client's own
transcripts, which hold the same text.

SQLite, because several servers write at once, one per client session, and because a
deletion has to remove the text from the file (`secure_delete`). A deleted ask leaves its
row with a hash of its questions, or the next import from the transcripts would restore it.

The entry is written before the page opens and completed when the ask ends, so a killed
session still leaves its question. Recording never fails an `ask`: an error goes to the log.

Rejected:

- **Reading the transcripts each time instead of recording.** They belong to one client,
  their format is not documented, and the client deletes old ones. They serve as a one-time
  import.
- **A JSON Lines file.** Deleting or completing an entry means rewriting the file while
  other servers append to it.
- **An MCP tool for the history.** See above; it would also cost every session its
  description.
