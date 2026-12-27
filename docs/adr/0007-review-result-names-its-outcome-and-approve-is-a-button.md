# A `review` result names its outcome, and Approve is its own button

Since [ADR 0010](./0010-stop-is-the-one-way-to-end-a-page-early.md), `cancelled` is `stopped`
and the Cancel button is Stop.

An empty Submit told the agent nothing: it could mean "all fine", "reviewed nothing" or
"gave up". Every `review` result now carries `outcome`: `approved`, `submitted`,
`cancelled` or `abandoned`. The `cancelled` and `abandoned` flags stay, so existing
callers keep working; `not_delivered` is unchanged and has no `outcome`.

The page has one primary button that follows the state, picked in a prototype (branch
`lab_proto_review_buttons`, option B of three): it reads Approve while the operator has
written no comment, page note or overall note, and Send N comments (Send review for
notes only) once something exists. Approve posts kind `approve`; the other posts
`submit`. Cancel stays the leave action (ADR 0002).

`approved` means nothing was left. The server does not trust the kind alone: an
`approve` that arrives with a comment, page note or overall note is reported as
`submitted`, so an agent may proceed on `approved` without reading the comments.

A live session (ADR 0004) takes the same buttons; Approve ends it with
`outcome: approved`.

Rejected: two always-visible buttons (A) and an Approve banner above the row (C). Both
show a second, mostly disabled control; B keeps one primary, as the rest of the action
row does.

The server log records how every `ask`, `show` and `review` call ended
(`review ended: outcome=approved comments=0`), never page content.
